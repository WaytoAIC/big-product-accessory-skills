from __future__ import annotations

import csv
import gzip
import hashlib
import importlib.util
import io
import json
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = (
    ROOT
    / "big-product-accessory-operator"
    / "scripts"
    / "aba_weekly_radar.py"
)
SPEC = importlib.util.spec_from_file_location("aba_weekly_radar_under_test", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
RADAR = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = RADAR
SPEC.loader.exec_module(RADAR)


HEADER = [
    "Search Term",
    "Search Frequency Rank",
    "#1 Clicked ASIN",
    "#1 Product Title",
    "#1 Click Share",
    "#1 Conversion Share",
    "#2 Clicked ASIN",
    "#2 Product Title",
    "#2 Click Share",
    "#2 Conversion Share",
    "#3 Clicked ASIN",
    "#3 Product Title",
    "#3 Click Share",
    "#3 Conversion Share",
]


def write_csv(
    path: Path,
    rows: list[list[object]],
    *,
    preamble: bool = False,
    week: str = "2026-W30",
    include_period: bool = True,
) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        if include_period:
            writer.writerow(["Report Period", week])
        if preamble:
            writer.writerow(["Amazon Brand Analytics", "Weekly Search Terms"])
            writer.writerow([])
        writer.writerow(HEADER)
        writer.writerows(rows)


def aba_row(
    keyword: str,
    rank: object,
    *,
    titles: list[str] | None = None,
    shares: list[object] | None = None,
) -> list[object]:
    titles = titles or []
    shares = shares or []
    row: list[object] = [keyword, rank]
    for index in range(3):
        title = titles[index] if index < len(titles) else ""
        share = shares[index] if index < len(shares) else ""
        row.extend(
            [
                f"B00000000{index + 1}" if title else "",
                title,
                share,
                "",
            ]
        )
    return row


def write_inline_xlsx(
    path: Path,
    rows: list[list[object]],
    *,
    sheet_name: str = "ABA",
) -> None:
    def column_name(index: int) -> str:
        value = index + 1
        result = ""
        while value:
            value, remainder = divmod(value - 1, 26)
            result = chr(ord("A") + remainder) + result
        return result

    xml_rows: list[str] = []
    for row_index, row in enumerate(rows, start=1):
        cells: list[str] = []
        for column_index, value in enumerate(row):
            reference = f"{column_name(column_index)}{row_index}"
            if isinstance(value, (int, float)):
                cells.append(f'<c r="{reference}"><v>{value}</v></c>')
            else:
                cells.append(
                    f'<c r="{reference}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'
                )
        xml_rows.append(f'<row r="{row_index}">{"".join(cells)}</row>')

    content_types = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>"""
    root_rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""
    workbook = f"""<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets><sheet name="{escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets>
</workbook>"""
    workbook_rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>"""
    worksheet = f"""<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData>{"".join(xml_rows)}</sheetData>
</worksheet>"""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/worksheets/sheet1.xml", worksheet)


def write_lingxing_json_gzip(
    path: Path,
    rows: list[dict[str, object]],
    *,
    period_start: str = "2026-07-19",
    period_end: str = "2026-07-25",
    report_type: str = "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT",
    report_period: str = "WEEK",
    marketplace_ids: list[str] | None = None,
) -> None:
    document = {
        "reportSpecification": {
            "reportType": report_type,
            "reportOptions": {"reportPeriod": report_period},
            "dataStartTime": period_start,
            "dataEndTime": period_end,
            "marketplaceIds": marketplace_ids or ["ATVPDKIKX0DER"],
        },
        "dataByDepartmentAndSearchTerm": rows,
    }
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(document, handle, ensure_ascii=False, indent=2)


def lingxing_click_row(
    keyword: str,
    rank: int,
    *,
    click_rank: int = 1,
    title: str | None = None,
) -> dict[str, object]:
    return {
        "departmentName": "Amazon.com",
        "searchTerm": keyword,
        "searchFrequencyRank": rank,
        "clickedAsin": f"B{rank:09d}",
        "clickedItemName": title or keyword,
        "clickShareRank": click_rank,
        "clickShare": 0.2,
        "conversionShare": 0.1,
    }


def lingxing_period_binding(
    *,
    week: str = "2026-W30",
    period_start: str = "2026-07-19",
    period_end: str = "2026-07-25",
) -> dict[str, object]:
    return {
        "source": "LINGXING_METADATA",
        "week_key": week,
        "period_start": period_start,
        "period_end": period_end,
        "calendar": "AMAZON_SUNDAY_SATURDAY",
        "metadata_sha256": "c" * 64,
    }


def classified_record(
    keyword: str,
    *,
    week: str,
    rank: int,
    titles: list[str] | None = None,
    source_row: int = 2,
) -> dict:
    record = {
        "source_row": source_row,
        "keyword_raw": keyword,
        "keyword_normalized": RADAR.normalize_search_term(keyword),
        "search_frequency_rank": rank,
        "top_products": [
            {
                "position": index,
                "asin": f"B00000000{index}",
                "title": title,
                "click_share": None,
                "conversion_share": None,
            }
            for index, title in enumerate(titles or [], start=1)
        ],
        "quality_flags": [],
    }
    return RADAR.classify_record(
        record,
        RADAR.load_seeds(RADAR.DEFAULT_FIXTURE_PATH),
        marketplace="US",
        week=week,
    )


def snapshot(
    week: str,
    records: list[dict],
    *,
    status: str = RADAR.ACCEPTED_STATUS,
    suffix: str = "",
) -> dict:
    return {
        "snapshot_id": f"ABA-{week}-{suffix or 'fixture'}",
        "source_sha256": f"sha-{week}-{suffix or 'fixture'}",
        "marketplace": "US",
        "week": week,
        "status": status,
        "record_count": len(records),
        "records": records,
        "quality_flags": [],
    }


class AbaTabularIngestTests(unittest.TestCase):
    def test_csv_header_autodetection_and_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "aba.csv"
            write_csv(
                source,
                [
                    aba_row(
                        "Ray-Ban   Meta",
                        "1,234",
                        titles=["Ray-Ban Meta Smart Glasses"],
                        shares=["25%"],
                    )
                ],
                preamble=True,
            )
            result = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="us",
                archive_dir=root / "archive",
                contract_path=root / "missing-contract.json",
                fixture_path=root / "missing-fixture.json",
            )

            self.assertEqual(result["status"], RADAR.ACCEPTED_STATUS)
            self.assertEqual(result["record_count"], 1)
            self.assertEqual(result["ingest_metadata"]["header_row"], 4)
            record = result["records"][0]
            self.assertEqual(record["keyword_normalized"], "ray ban meta")
            self.assertEqual(record["search_frequency_rank"], 1234)
            self.assertEqual(record["top_products"][0]["click_share"], "0.25")
            self.assertEqual(record["discovery_channel"], RADAR.DIRECT_CHANNEL)
            self.assertEqual(record["stage_allocation"], RADAR.ANCHOR_STAGE)

    def test_embedded_period_columns_bind_to_cli_week_and_preserve_headers(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "aba-with-period.csv"
            period_header = HEADER + [
                "Report Period",
                "Report Start Date",
                "Report End Date",
            ]
            with source.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(period_header)
                writer.writerow(
                    aba_row("ray ban meta", 1)
                    + ["2026-W30", "2026-07-20", "2026-07-26"]
                )
            snapshot_result = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            self.assertEqual(snapshot_result["status"], RADAR.ACCEPTED_STATUS)
            self.assertEqual(
                snapshot_result["ingest_metadata"]["raw_headers"],
                period_header,
            )
            self.assertEqual(
                snapshot_result["ingest_metadata"]["normalized_headers"][-3:],
                ["report_period", "period_start", "period_end"],
            )
            projected = RADAR.project_snapshot_artifact(
                snapshot_result, contract_path=root / "missing.json"
            )
            self.assertEqual(projected["quality"]["raw_headers"], period_header)
            self.assertEqual(
                projected["quality"]["normalized_headers"][-3:],
                ["report_period", "period_start", "period_end"],
            )

    def test_embedded_period_mismatch_and_unbound_cadence_fail_closed(self) -> None:
        cases = (
            ("Report Period", "2026-W29", "REPORT_PERIOD_MISMATCH"),
            ("Report Start Date", "2026-07-13", "REPORT_PERIOD_MISMATCH"),
            ("Report End Date", "2026-08-02", "REPORT_PERIOD_MISMATCH"),
            ("Report Period", "WEEK", "REPORT_PERIOD_UNBOUND"),
        )
        for header, value, code in cases:
            with self.subTest(header=header, value=value):
                with tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    source = root / "aba.csv"
                    with source.open("w", encoding="utf-8", newline="") as handle:
                        writer = csv.writer(handle)
                        writer.writerow(HEADER + [header])
                        writer.writerow(aba_row("ray ban meta", 1) + [value])
                    with self.assertRaisesRegex(RADAR.RadarError, code):
                        RADAR.ingest_snapshot(
                            source,
                            week="2026-W30",
                            marketplace="US",
                            archive_dir=root / "archive",
                            contract_path=root / "missing.json",
                            fixture_path=root / "missing-fixture.json",
                        )

    def test_periodless_manual_export_and_mismatched_preamble_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            periodless = root / "periodless.csv"
            write_csv(
                periodless,
                [aba_row("ray ban meta", 1)],
                include_period=False,
            )
            with self.assertRaisesRegex(
                RADAR.RadarError, "REPORT_PERIOD_MISSING"
            ):
                RADAR.ingest_snapshot(
                    periodless,
                    week="2026-W30",
                    marketplace="US",
                    archive_dir=root / "archive",
                    contract_path=root / "missing.json",
                    fixture_path=root / "missing-fixture.json",
                )
            mismatch = root / "mismatched-preamble.csv"
            write_csv(
                mismatch,
                [aba_row("ray ban meta", 1)],
                week="2026-W29",
            )
            with self.assertRaisesRegex(
                RADAR.RadarError, "REPORT_PERIOD_MISMATCH"
            ):
                RADAR.ingest_snapshot(
                    mismatch,
                    week="2026-W30",
                    marketplace="US",
                    archive_dir=root / "archive",
                    contract_path=root / "missing.json",
                    fixture_path=root / "missing-fixture.json",
                )

    def test_verified_provider_metadata_can_bind_a_periodless_report(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "lingxing.csv"
            write_csv(
                source,
                [aba_row("ray ban meta", 1)],
                include_period=False,
            )
            result = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
                provider_adapter=RADAR.LINGXING_ERP_ADAPTER,
                provider_period_binding={
                    "source": "LINGXING_METADATA",
                    "week_key": "2026-W30",
                    "period_start": "2026-07-20",
                    "period_end": "2026-07-26",
                    "metadata_sha256": "b" * 64,
                },
            )
            self.assertEqual(result["status"], RADAR.ACCEPTED_STATUS)
            projected = RADAR.project_snapshot_artifact(
                result, contract_path=root / "missing.json"
            )
            self.assertEqual(
                projected["report_period"]["binding_source"],
                "PROVIDER_METADATA",
            )
            self.assertEqual(
                projected["report_period"]["binding_sha256"], "b" * 64
            )

    def test_xlsx_embedded_period_mismatch_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "aba.xlsx"
            write_inline_xlsx(
                source,
                [
                    HEADER + ["Report Period"],
                    aba_row("ray ban meta", 1)
                    + ["2026-07-13 through 2026-07-19"],
                ],
            )
            with self.assertRaisesRegex(
                RADAR.RadarError, "REPORT_PERIOD_MISMATCH"
            ):
                RADAR.ingest_snapshot(
                    source,
                    week="2026-W30",
                    marketplace="US",
                    archive_dir=root / "archive",
                    contract_path=root / "missing.json",
                    fixture_path=root / "missing-fixture.json",
                )

    def test_missing_and_zero_rank_are_null_not_zero_demand(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "aba.csv"
            write_csv(
                source,
                [
                    aba_row("ray ban meta", ""),
                    aba_row("stanley quencher", 0),
                ],
            )
            result = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            for record in result["records"]:
                self.assertIsNone(record["search_frequency_rank"])
                self.assertTrue(
                    any("SEARCH_FREQUENCY_RANK" in item for item in record["quality_flags"])
                )

    def test_missing_rank_header_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "missing-rank.csv"
            with source.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["Search Term", "#1 Clicked ASIN"])
                writer.writerow(["ray ban meta", "B000000001"])
            _, config = RADAR.load_contract(root / "missing.json")
            matrix = RADAR.read_tabular(source, config=config)
            with self.assertRaisesRegex(RADAR.RadarError, "HEADER_NOT_FOUND"):
                RADAR.normalize_records(
                    matrix,
                    aliases=RADAR._contract_header_aliases({}),
                    config=config,
                )

    def test_stdlib_xlsx_reader_parses_inline_strings(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "aba.xlsx"
            write_inline_xlsx(
                source,
                [
                    ["Report Period", "2026-W30"],
                    ["Report", "ABA weekly"],
                    HEADER,
                    aba_row(
                        "replacement lenses for ray ban meta",
                        77,
                        titles=["Replacement Lenses Compatible with Ray-Ban Meta"],
                        shares=["0.4"],
                    ),
                ],
            )
            result = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
                sheet_name="ABA",
            )
            record = result["records"][0]
            self.assertEqual(record["search_frequency_rank"], 77)
            self.assertEqual(record["discovery_channel"], RADAR.REVERSE_CHANNEL)
            self.assertEqual(record["stage_allocation"], RADAR.ECOSYSTEM_STAGE)

    def test_xlsx_sheet_name_and_unsupported_format_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            xlsx = root / "aba.xlsx"
            write_inline_xlsx(xlsx, [HEADER, aba_row("ray ban meta", 1)])
            _, config = RADAR.load_contract(root / "missing.json")
            with self.assertRaisesRegex(RADAR.RadarError, "SHEET_NOT_FOUND"):
                RADAR.read_tabular(xlsx, config=config, sheet_name="missing")

            xls = root / "aba.xls"
            xls.write_bytes(b"not an xlsx")
            with self.assertRaisesRegex(RADAR.RadarError, "UNSUPPORTED_FORMAT"):
                RADAR.read_tabular(xls, config=config)


class AbaLingxingGzipIngestTests(unittest.TestCase):
    def test_native_gzip_streams_groups_and_preserves_provider_period(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "aba.json.gz"
            rows: list[dict[str, object]] = []
            for click_rank in (1, 2, 3):
                rows.append(
                    lingxing_click_row(
                        "ray ban meta",
                        10,
                        click_rank=click_rank,
                        title="Ray-Ban Meta Smart Glasses",
                    )
                )
            for click_rank in (1, 2, 3):
                rows.append(
                    lingxing_click_row(
                        "replacement lenses for ray ban meta",
                        20,
                        click_rank=click_rank,
                        title="Replacement Lenses Compatible with Ray-Ban Meta",
                    )
                )
            write_lingxing_json_gzip(source, rows)
            result = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
                full_export_declared=True,
                provider_adapter=RADAR.LINGXING_ERP_ADAPTER,
                provider_period_binding=lingxing_period_binding(),
            )

            self.assertEqual(result["status"], RADAR.ACCEPTED_STATUS)
            self.assertEqual(result["period_start"], "2026-07-19")
            self.assertEqual(result["period_end"], "2026-07-25")
            self.assertEqual(result["record_count"], 2)
            self.assertEqual(result["ingest_metadata"]["raw_record_count"], 6)
            self.assertEqual(
                result["ingest_metadata"]["normalized_search_term_count"], 2
            )
            self.assertTrue(result["ingest_metadata"]["full_report_scanned"])
            self.assertEqual(len(result["records"]), 2)
            self.assertEqual(
                {
                    record["discovery_channel"] for record in result["records"]
                },
                {RADAR.DIRECT_CHANNEL, RADAR.REVERSE_CHANNEL},
            )
            self.assertTrue(
                all(
                    ":2026-07-25:" in record["observation_id"]
                    for record in result["records"]
                )
            )

            projected = RADAR.project_snapshot_artifact(
                result, contract_path=root / "missing.json"
            )
            self.assertEqual(
                projected["report_period"],
                {
                    "week_key": "2026-W30",
                    "period_start": "2026-07-19",
                    "period_end": "2026-07-25",
                    "binding_source": "EMBEDDED_AND_PROVIDER_METADATA",
                    "binding_sha256": "c" * 64,
                },
            )
            self.assertEqual(projected["raw_file"]["format"], "JSON_GZIP")
            self.assertEqual(projected["raw_file"]["media_type"], "application/json")
            self.assertEqual(projected["raw_file"]["content_encoding"], "gzip")
            self.assertEqual(
                projected["quality"]["observation_retention"],
                "BOUNDED_TOP_CANDIDATE_EVIDENCE",
            )
            self.assertEqual(projected["quality"]["source_click_rows"], 6)
            self.assertEqual(projected["quality"]["parsed_rows"], 2)
            self.assertEqual(projected["quality"]["retained_observation_count"], 2)

    def test_native_period_and_report_specification_fail_closed(self) -> None:
        cases = (
            (
                {
                    "period_start": "2026-07-20",
                    "period_end": "2026-07-26",
                },
                lingxing_period_binding(
                    period_start="2026-07-20", period_end="2026-07-26"
                ),
                "INVALID_PROVIDER_REPORT_PERIOD",
            ),
            (
                {
                    "period_start": "2026-07-12",
                    "period_end": "2026-07-18",
                },
                lingxing_period_binding(
                    week="2026-W29",
                    period_start="2026-07-12",
                    period_end="2026-07-18",
                ),
                "REPORT_PERIOD_MISMATCH",
            ),
            (
                {"report_type": "WRONG_REPORT"},
                lingxing_period_binding(),
                "INVALID_PROVIDER_REPORT_TYPE",
            ),
        )
        for writer_options, binding, code in cases:
            with self.subTest(code=code):
                with tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    source = root / "aba.json.gz"
                    write_lingxing_json_gzip(
                        source,
                        [lingxing_click_row("ray ban meta", 1)],
                        **writer_options,
                    )
                    with self.assertRaisesRegex(RADAR.RadarError, code):
                        RADAR.ingest_snapshot(
                            source,
                            week="2026-W30",
                            marketplace="US",
                            archive_dir=root / "archive",
                            contract_path=root / "missing.json",
                            fixture_path=root / "missing-fixture.json",
                            provider_adapter=RADAR.LINGXING_ERP_ADAPTER,
                            provider_period_binding=binding,
                        )

    def test_provider_limits_are_contract_bound_and_ratio_is_enforced(self) -> None:
        _, config = RADAR.load_contract(RADAR.DEFAULT_CONTRACT_PATH)
        self.assertEqual(config.max_provider_gzip_bytes, 1_073_741_824)
        self.assertEqual(config.max_provider_uncompressed_bytes, 8_589_934_592)
        self.assertEqual(config.max_provider_click_rows, 15_000_000)
        self.assertEqual(config.max_provider_search_terms, 5_000_000)
        self.assertEqual(config.max_provider_json_object_bytes, 1_048_576)
        self.assertEqual(config.max_provider_compression_ratio, 200)

        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "bomb.json.gz"
            rows = [
                lingxing_click_row(
                    f"Device X{index}",
                    index,
                    title="x" * 10_000,
                )
                for index in range(1, 20)
            ]
            write_lingxing_json_gzip(source, rows)
            strict_ratio = RADAR.DiscoveryConfig(
                max_provider_compression_ratio=1,
            )
            with self.assertRaisesRegex(
                RADAR.RadarError, "SUSPICIOUS_COMPRESSION_RATIO"
            ):
                list(RADAR._iter_lingxing_json_events(source, strict_ratio))

    def test_bounded_retention_scans_all_rows_and_preserves_six_four_review(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "aba.json.gz"
            rows = [
                lingxing_click_row(
                    f"Device X{index}",
                    index,
                    title=f"Device X{index}",
                )
                for index in range(1, 36)
            ]
            rows.extend(
                lingxing_click_row(
                    f"case for Device R{index}",
                    100 + index,
                    title=f"Protective Case Compatible with Device R{index}",
                )
                for index in range(1, 36)
            )
            write_lingxing_json_gzip(source, rows)
            result = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
                provider_adapter=RADAR.LINGXING_ERP_ADAPTER,
                provider_period_binding=lingxing_period_binding(),
            )
            self.assertEqual(result["record_count"], 70)
            self.assertEqual(result["ingest_metadata"]["raw_record_count"], 70)
            self.assertEqual(
                result["ingest_metadata"]["retained_candidate_counts"],
                {"direct": 30, "reverse": 30},
            )
            self.assertEqual(len(result["records"]), 60)
            self.assertEqual(
                result["ingest_metadata"][
                    "classification_skipped_after_bounds_filled"
                ],
                5,
            )

            radar = RADAR.build_radar(
                result,
                [],
                run_id="RUN-LINGXING-BOUNDED",
                contract_path=root / "missing.json",
            )
            self.assertEqual(len(radar["candidate_pool"]), 30)
            self.assertEqual(
                radar["shortlist_counts"],
                {"direct": 6, "reverse": 4, "total": 10},
            )
            pool_ids = {
                item["entity_id"] for item in radar["candidate_pool"]
            }
            self.assertTrue(
                {
                    item["entity_id"] for item in radar["shortlist"]
                }.issubset(pool_ids)
            )


class AbaSnapshotStateTests(unittest.TestCase):
    def test_archive_is_private_atomic_and_reports_actual_size(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.csv"
            payload = b"search term,rank\nray ban meta,1\n"
            source.write_bytes(payload)
            archived, sha256, reused, byte_size = RADAR.archive_source(
                source,
                root / "archive",
                max_bytes=1024,
            )
            self.assertFalse(reused)
            self.assertEqual(byte_size, len(payload))
            self.assertEqual(archived.read_bytes(), payload)
            self.assertEqual(
                stat.S_IMODE((root / "archive").stat().st_mode), 0o700
            )
            self.assertEqual(stat.S_IMODE(archived.stat().st_mode), 0o600)

            replay = RADAR.archive_source(
                source,
                root / "archive",
                max_bytes=1024,
            )
            self.assertEqual(replay, (archived, sha256, True, len(payload)))

    def test_archive_never_overwrites_a_preexisting_target(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.csv"
            payload = b"trusted bytes"
            source.write_bytes(payload)
            sha256 = hashlib.sha256(payload).hexdigest()
            archive_dir = root / "archive"
            archive_dir.mkdir()
            target = archive_dir / f"{sha256}.csv"
            target.write_bytes(b"attacker bytes")

            with self.assertRaisesRegex(RADAR.RadarError, "ARCHIVE_COLLISION"):
                RADAR.archive_source(source, archive_dir, max_bytes=1024)
            self.assertEqual(target.read_bytes(), b"attacker bytes")

    def test_archive_streaming_cap_catches_source_growth(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.csv"
            source.write_bytes(b"small")
            resolved_source = source.resolve()
            original_open = Path.open

            def growing_open(path: Path, *args: object, **kwargs: object):
                if path == resolved_source and args and args[0] == "rb":
                    return io.BytesIO(b"x" * 33)
                return original_open(path, *args, **kwargs)

            with mock.patch.object(Path, "open", growing_open):
                with self.assertRaisesRegex(RADAR.RadarError, "INPUT_TOO_LARGE"):
                    RADAR.archive_source(
                        source,
                        root / "archive",
                        max_bytes=32,
                    )
            self.assertEqual(list((root / "archive").iterdir()), [])

    def test_sha_archive_and_same_source_are_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "aba.csv"
            write_csv(source, [aba_row("ray ban meta", 1)])
            first = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            second = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                history=[first],
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            self.assertEqual(first["snapshot_id"], second["snapshot_id"])
            self.assertEqual(first["source_sha256"], second["source_sha256"])
            self.assertTrue(second["archive_reused"])
            self.assertEqual(second["status"], RADAR.IDEMPOTENT_STATUS)
            self.assertEqual(second["ingest_status"], RADAR.IDEMPOTENT_STATUS)
            self.assertEqual(second["records"], [])
            projected = RADAR.project_snapshot_artifact(
                second, contract_path=root / "missing.json"
            )
            self.assertEqual(
                projected["ingestion_state"], RADAR.IDEMPOTENT_STATUS
            )
            self.assertEqual(projected["observations"], [])
            self.assertFalse(projected["market_evidence_eligible"])
            self.assertEqual(len(list((root / "archive").glob("*.csv"))), 1)

    def test_full_radar_replay_reuses_existing_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "aba.csv"
            output = root / "run"
            write_csv(source, [aba_row("ray ban meta", 1)])
            first_snapshot, first_radar = RADAR.run_weekly_radar(
                source,
                week="2026-W30",
                marketplace="US",
                output_dir=output,
                history_dir=output,
                run_id="RUN-TEST-FULL-REPLAY",
                contract_path=root / "missing.json",
                fixture_path=RADAR.DEFAULT_FIXTURE_PATH,
            )
            second_snapshot, second_radar = RADAR.run_weekly_radar(
                source,
                week="2026-W30",
                marketplace="US",
                output_dir=output,
                history_dir=output,
                run_id="RUN-TEST-FULL-REPLAY",
                contract_path=root / "missing.json",
                fixture_path=RADAR.DEFAULT_FIXTURE_PATH,
            )
            self.assertEqual(first_snapshot["status"], RADAR.ACCEPTED_STATUS)
            self.assertEqual(second_snapshot["status"], RADAR.IDEMPOTENT_STATUS)
            self.assertEqual(first_radar, second_radar)
            self.assertEqual(
                json.loads((output / "snapshot.json").read_text(encoding="utf-8"))[
                    "ingestion_state"
                ],
                RADAR.ACCEPTED_STATUS,
            )

    def test_different_sha_in_same_week_is_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first_path = root / "first.csv"
            second_path = root / "second.csv"
            write_csv(first_path, [aba_row("ray ban meta", 1)])
            write_csv(second_path, [aba_row("stanley quencher", 2)])
            first = RADAR.ingest_snapshot(
                first_path,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            second = RADAR.ingest_snapshot(
                second_path,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                history=[first],
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            self.assertEqual(second["status"], RADAR.CONFLICT_STATUS)
            self.assertEqual(second["conflicts_with"], [first["snapshot_id"]])
            self.assertIn("SAME_WEEK_SOURCE_CONFLICT", second["quality_flags"])

    def test_same_raw_sha_cannot_be_reused_across_week_keys(self) -> None:
        candidate = snapshot(
            "2026-W30",
            [classified_record("ray ban meta", week="2026-W30", rank=1)],
        )
        candidate["source_sha256"] = "a" * 64
        prior = snapshot(
            "2026-W29",
            [classified_record("ray ban meta", week="2026-W29", rank=1)],
        )
        prior["source_sha256"] = candidate["source_sha256"]
        _, config = RADAR.load_contract(Path("/definitely/missing.json"))
        result = RADAR.evaluate_snapshot_status(candidate, [prior], config)
        self.assertEqual(result["status"], RADAR.QUARANTINED_STATUS)
        self.assertIn(
            "SOURCE_SHA_REUSED_ACROSS_PERIODS", result["quality_flags"]
        )

    def test_conflicted_week_is_excluded_from_completeness_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "current.csv"
            write_csv(source, [aba_row(f"brand modelx{index}", index + 1) for index in range(69)])
            history = [
                snapshot(week, [], suffix=f"accepted-{week}")
                | {"record_count": 100}
                for week in ("2026-W26", "2026-W27", "2026-W28", "2026-W29")
            ]
            history.append(
                snapshot(
                    "2026-W28",
                    [],
                    status=RADAR.CONFLICT_STATUS,
                    suffix="conflict",
                )
            )
            result = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                history=history,
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            self.assertEqual(result["status"], RADAR.ACCEPTED_STATUS)
            self.assertIn(
                "INSUFFICIENT_COMPLETENESS_HISTORY", result["quality_flags"]
            )
            self.assertNotIn("completeness_baseline", result)

    def test_below_seventy_percent_of_four_week_median_is_quarantined(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "small.csv"
            write_csv(
                source,
                [aba_row(f"brand model {index}", index + 1) for index in range(69)],
            )
            history = [
                {
                    "snapshot_id": f"baseline-{week}",
                    "source_sha256": f"sha-{week}",
                    "marketplace": "US",
                    "week": week,
                    "status": RADAR.ACCEPTED_STATUS,
                    "record_count": 100,
                    "records": [],
                }
                for week in ("2026-W26", "2026-W27", "2026-W28", "2026-W29")
            ]
            result = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                history=history,
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            self.assertEqual(result["status"], RADAR.QUARANTINED_STATUS)
            self.assertEqual(
                result["completeness_baseline"]["median_row_count"], "100"
            )
            self.assertIn(
                "ROW_COUNT_BELOW_70_PERCENT_BASELINE", result["quality_flags"]
            )
            radar = RADAR.build_radar(
                result,
                history,
                run_id="RUN-TEST-QUARANTINE",
                contract_path=root / "missing.json",
            )
            self.assertEqual(radar["status"], "SNAPSHOT_NOT_ELIGIBLE")
            self.assertEqual(radar["candidate_pool"], [])

    def test_exactly_seventy_percent_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "boundary.csv"
            write_csv(
                source,
                [aba_row(f"brand model {index}", index + 1) for index in range(70)],
            )
            history = [
                {
                    "snapshot_id": f"baseline-{week}",
                    "source_sha256": f"sha-{week}",
                    "marketplace": "US",
                    "week": week,
                    "status": RADAR.ACCEPTED_STATUS,
                    "record_count": 100,
                    "records": [],
                }
                for week in ("2026-W26", "2026-W27", "2026-W28", "2026-W29")
            ]
            result = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                history=history,
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            self.assertEqual(result["status"], RADAR.ACCEPTED_STATUS)

    def test_less_than_four_accepted_baselines_does_not_quarantine(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "small-with-short-history.csv"
            write_csv(source, [aba_row("ray ban meta", 1)])
            history = [
                {
                    "snapshot_id": "only-baseline",
                    "source_sha256": "sha-only-baseline",
                    "marketplace": "US",
                    "week": "2026-W29",
                    "status": RADAR.ACCEPTED_STATUS,
                    "record_count": 100,
                    "records": [],
                }
            ]
            result = RADAR.ingest_snapshot(
                source,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                history=history,
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            self.assertEqual(result["status"], RADAR.ACCEPTED_STATUS)
            self.assertIn(
                "INSUFFICIENT_COMPLETENESS_HISTORY", result["quality_flags"]
            )

    def test_duplicate_observation_collapses_or_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            exact_path = root / "exact.csv"
            conflict_path = root / "conflict.csv"
            exact_row = aba_row("ray ban meta", 1)
            write_csv(exact_path, [exact_row, exact_row])
            write_csv(
                conflict_path,
                [
                    aba_row("ray ban meta", 1),
                    aba_row("Ray-Ban Meta", 2),
                ],
                week="2026-W31",
            )
            exact = RADAR.ingest_snapshot(
                exact_path,
                week="2026-W30",
                marketplace="US",
                archive_dir=root / "archive",
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            self.assertEqual(exact["record_count"], 1)
            self.assertIn("DUPLICATE_OBSERVATION_COLLAPSED", exact["quality_flags"])

            conflict = RADAR.ingest_snapshot(
                conflict_path,
                week="2026-W31",
                marketplace="US",
                archive_dir=root / "archive",
                contract_path=root / "missing.json",
                fixture_path=root / "missing-fixture.json",
            )
            self.assertEqual(conflict["status"], RADAR.CONFLICT_STATUS)
            self.assertEqual(
                conflict["conflict_type"], "SAME_OBSERVATION_DIFFERENT_VALUES"
            )

    def test_missing_week_markers_distinguish_quarantine(self) -> None:
        snapshots = [
            snapshot("2026-W27", [], status=RADAR.ACCEPTED_STATUS),
            snapshot("2026-W29", [], status=RADAR.QUARANTINED_STATUS),
            snapshot("2026-W30", [], status=RADAR.ACCEPTED_STATUS),
        ]
        missing = RADAR.mark_missing_weeks(
            snapshots,
            current_week="2026-W30",
            marketplace="US",
            window=4,
        )
        by_week = {item["week"]: item for item in missing}
        self.assertEqual(set(by_week), {"2026-W28", "2026-W29"})
        self.assertTrue(
            all(
                item["status"] == RADAR.MISSING_SNAPSHOT_STATUS
                for item in missing
            )
        )
        self.assertEqual(by_week["2026-W29"]["reason"], RADAR.QUARANTINED_STATUS)
        self.assertEqual(by_week["2026-W28"]["observed_statuses"], [])


class AbaResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.seeds = RADAR.load_seeds(RADAR.DEFAULT_FIXTURE_PATH)

    def resolve_one(self, text: str) -> dict:
        entities = RADAR.resolve_entities(text, self.seeds)
        self.assertEqual(len(entities), 1, text)
        return entities[0]

    def test_fixture_entity_file_is_merged_with_builtin_seeds(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = Path(temp) / "fixture.json"
            fixture.write_text(
                json.dumps(
                    {
                        "seeds": [
                            {
                                "entity_id": "acme-rv-x200",
                                "canonical_name": "Acme RV X200",
                                "entity_type": "rv",
                                "aliases": ["acme x200"],
                                "required_boundary_fields": [
                                    "model_year",
                                    "floorplan",
                                    "chassis",
                                ],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            entities = RADAR.resolve_entities(
                "storage tray compatible with Acme X200", RADAR.load_seeds(fixture)
            )
            self.assertEqual([item["entity_id"] for item in entities], ["acme-rv-x200"])
            self.assertEqual(entities[0]["entity_type"], "rv")

    def test_unknown_products_can_be_proposed_without_fixture_boost(self) -> None:
        switch = self.resolve_one("nintendo switch 2")
        self.assertEqual(switch["resolution_status"], "PROPOSED")
        self.assertEqual(switch["model_tree"]["nodes"], [])
        self.assertEqual(switch["proposal_signal"], "MODEL_TOKEN")

        vision = classified_record(
            "apple vision pro",
            week="2026-W30",
            rank=3,
            titles=["Apple Vision Pro"],
        )
        self.assertEqual(len(vision["entities"]), 1)
        self.assertEqual(
            vision["entities"][0]["resolution_status"], "PROPOSED"
        )
        self.assertEqual(
            vision["entities"][0]["proposal_signal"],
            "EXACT_HERO_TITLE",
        )
        self.assertEqual(
            vision["stage_allocation"],
            RADAR.DISCOVERY_STAGE,
        )
        self.assertEqual(vision["discovery_channel"], RADAR.NO_CHANNEL)
        self.assertIn(
            "EXACT_TITLE_WITHOUT_MODEL_BOUNDARY",
            vision["quality_flags"],
        )

        reverse = classified_record(
            "case for apple vision pro",
            week="2026-W30",
            rank=4,
            titles=["Protective Case Compatible with Apple Vision Pro"],
        )
        self.assertEqual(len(reverse["entities"]), 1)
        self.assertEqual(reverse["stage_allocation"], RADAR.ECOSYSTEM_STAGE)

        phone_protector = classified_record(
            "iphone 17 pro max screen protector",
            week="2026-W30",
            rank=5,
            titles=["Tempered Glass Screen Protector for iPhone 17 Pro Max"],
        )
        self.assertEqual(
            phone_protector["entities"][0]["canonical_name"],
            "iPhone 17 Pro Max",
        )
        self.assertEqual(
            phone_protector["stage_allocation"],
            RADAR.ECOSYSTEM_STAGE,
        )

    def test_generic_or_media_terms_do_not_become_models_from_title_substrings(
        self,
    ) -> None:
        cases = (
            (
                "paper towels",
                [
                    "Bounty Quick Size Paper Towels, White, 8 Family Rolls",
                    "Amazon Basics 2-Ply Paper Towels",
                    "Brawny Tear-A-Square Paper Towels",
                ],
            ),
            (
                "masters of the universe",
                [
                    "Masters of the Universe Origins Action Figure",
                    "Mattel Masters of the Universe Toy Set",
                    "Masters of the Universe Graphic Novel",
                ],
            ),
            (
                "magnesium glycinate",
                [
                    "Nature Made Magnesium Glycinate 200 mg Capsules",
                    "Magnesium Glycinate Supplement with Vitamin D",
                    "High Absorption Magnesium Glycinate Tablets",
                ],
            ),
            (
                "2 inch binder",
                [
                    "Amazon Basics 2 Inch Binder with D-Rings",
                    "Avery Heavy-Duty 2 Inch Binder",
                    "Cardinal Economy 2 Inch Binder",
                ],
            ),
            (
                "the devil wears prada 2",
                [
                    "The Devil Wears Prada 2 Movie Poster",
                    "The Devil Wears Prada 2 Novel",
                    "The Devil Wears Prada 2 Collectible",
                ],
            ),
        )
        for keyword, titles in cases:
            with self.subTest(keyword=keyword):
                record = classified_record(
                    keyword,
                    week="2026-W30",
                    rank=1,
                    titles=titles,
                )
                self.assertEqual(record["entities"], [])
                self.assertEqual(
                    record["stage_allocation"],
                    RADAR.DISCOVERY_STAGE,
                )
                self.assertEqual(
                    record["discovery_channel"],
                    RADAR.NO_CHANNEL,
                )
        for keyword in ("3d printer", "vitamin d3 k2", "cr2032 batteries"):
            with self.subTest(keyword=keyword, direct_resolution=True):
                self.assertEqual(
                    RADAR.resolve_entities(keyword, self.seeds),
                    [],
                )
        exact_generic = classified_record(
            "swimwear women",
            week="2026-W30",
            rank=1,
            titles=["Swimwear Women"],
        )
        self.assertEqual(
            exact_generic["stage_allocation"],
            RADAR.DISCOVERY_STAGE,
        )
        self.assertEqual(exact_generic["discovery_channel"], RADAR.NO_CHANNEL)
        compatibility_shaped_generic = classified_record(
            "cover ups for swimwear women",
            week="2026-W30",
            rank=2,
            titles=[
                "Women's Beach Cover Up Dress",
                "Swimsuit Coverup for Women",
                "Women's Crochet Cover Up",
            ],
        )
        self.assertEqual(compatibility_shaped_generic["entities"], [])
        self.assertEqual(
            compatibility_shaped_generic["stage_allocation"],
            RADAR.DISCOVERY_STAGE,
        )

    def test_compound_models_are_split_but_discovery_only(self) -> None:
        record = classified_record(
            "tesla model 3/y floor mats", week="2026-W30", rank=100
        )
        self.assertEqual(
            {item["entity_id"] for item in record["entities"]},
            {"tesla-model-3", "tesla-model-y"},
        )
        self.assertEqual(record["stage_allocation"], RADAR.DISCOVERY_STAGE)
        self.assertEqual(record["discovery_channel"], RADAR.NO_CHANNEL)
        self.assertIn("MULTI_ENTITY", record["quality_flags"])

        xbox_record = classified_record(
            "xbox series x/s charging dock", week="2026-W30", rank=101
        )
        self.assertEqual(
            {item["entity_id"] for item in xbox_record["entities"]},
            {"xbox-series-x", "xbox-series-s"},
        )
        self.assertEqual(
            xbox_record["stage_allocation"], RADAR.DISCOVERY_STAGE
        )
        self.assertIn("MULTI_ENTITY", xbox_record["quality_flags"])

    def test_golden_entities_keep_required_compatibility_boundaries(self) -> None:
        model_3 = self.resolve_one("tesla model 3")
        model_y = self.resolve_one("tesla model y")
        self.assertNotEqual(model_3["entity_id"], model_y["entity_id"])
        self.assertEqual(
            set(model_3["required_boundary_fields"]),
            {"model_year", "refresh_generation", "region", "trim_when_relevant"},
        )

        ps5 = self.resolve_one("ps5")
        xbox = self.resolve_one("xbox series x")
        self.assertNotEqual(ps5["entity_id"], xbox["entity_id"])
        self.assertEqual(
            set(ps5["required_boundary_fields"]),
            {"hardware_generation", "drive_configuration", "region"},
        )
        self.assertEqual(
            set(xbox["required_boundary_fields"]),
            {"hardware_generation", "physical_form", "region"},
        )

        iphone = self.resolve_one("iphone 15")
        stanley = self.resolve_one("stanley quencher")
        ninja = self.resolve_one("ninja af400")
        self.assertEqual(
            set(iphone["required_boundary_fields"]),
            {"model", "body_dimensions", "region"},
        )
        self.assertEqual(
            set(stanley["required_boundary_fields"]),
            {"capacity", "lid_generation", "structure_generation"},
        )
        self.assertEqual(
            set(ninja["required_boundary_fields"]),
            {"regional_sku", "capacity", "dual_basket_dimensions"},
        )
        self.assertEqual(
            self.resolve_one("iphone 15 pro max case")["boundaries"][
                "variant_tokens"
            ],
            ["iphone_15_pro_max"],
        )
        self.assertEqual(
            self.resolve_one("iphone 15 pro max case")["entity_id"],
            "iphone-15-pro-max",
        )
        self.assertEqual(
            self.resolve_one("iphone 15 plus case")["entity_id"],
            "iphone-15-plus",
        )
        ps5_slim = self.resolve_one("ps5 slim digital stand")
        self.assertEqual(ps5_slim["boundaries"]["variant_tokens"], ["ps5_slim"])
        self.assertEqual(
            ps5_slim["boundaries"]["drive_configurations"], ["digital"]
        )
        self.assertEqual(ps5_slim["entity_id"], "playstation-5-slim-digital")
        self.assertIn(
            "playstation-5-slim-digital",
            {
                item["node_id"]
                for item in ps5_slim["model_tree"]["nodes"]
            },
        )
        ninja_uk = self.resolve_one("ninja af400 uk 9.5l liner")
        self.assertEqual(ninja_uk["boundaries"]["regions"], ["UK"])
        self.assertEqual(ninja_uk["boundaries"]["capacities"], ["9.5l"])
        ninja_record = classified_record(
            "ninja af400 uk 9.5l liner", week="2026-W30", rank=5
        )
        self.assertEqual(ninja_record["intent_primary"], "MARKETPLACE_MISMATCH")
        self.assertEqual(ninja_record["stage_allocation"], RADAR.DISCOVERY_STAGE)
        self.assertIn(
            "OFFICIAL_US_MODEL_MATCH_REQUIRED", ninja_record["quality_flags"]
        )

    def test_camera_family_fixtures_cannot_pass_identity_directly(self) -> None:
        for query in ("sony alpha", "canon eos r"):
            entity = self.resolve_one(query)
            self.assertEqual(entity["resolution_status"], "AMBIGUOUS")
            classified = RADAR.classify_record(
                {
                    "source_row": 1,
                    "keyword_raw": query,
                    "keyword_normalized": RADAR.normalize_search_term(query),
                    "search_frequency_rank": 1,
                    "top_products": [],
                    "quality_flags": [],
                },
                self.seeds,
                marketplace="US",
                week="2026-W30",
            )
            self.assertEqual(classified["stage_allocation"], RADAR.DISCOVERY_STAGE)
            self.assertEqual(classified["discovery_channel"], RADAR.NO_CHANNEL)
        self.assertEqual(
            self.resolve_one("sony e-mount camera cage")["resolution_status"],
            "RESOLVED",
        )
        canon_body = self.resolve_one("canon eos r6 mark ii cage")
        self.assertEqual(canon_body["entity_id"], "canon-eos-r6-mark-ii")
        self.assertEqual(
            canon_body["canonical_name"], "Canon EOS R6 Mark II"
        )
        self.assertEqual(canon_body["resolution_status"], "RESOLVED")
        self.assertEqual(
            self.resolve_one("sony a6700 camera cage")["entity_id"],
            "sony-alpha-a6700",
        )
        self.assertEqual(
            self.resolve_one("sony a7r v camera cage")["entity_id"],
            "sony-alpha-a7r-v",
        )

    def test_negative_fixture_categories_never_resolve_to_candidates(self) -> None:
        fixture = json.loads(
            RADAR.DEFAULT_FIXTURE_PATH.read_text(encoding="utf-8")
        )
        for item in fixture["negative_fixtures"]:
            query = item["input"]
            self.assertEqual(RADAR.resolve_entities(query, self.seeds), [], query)
            classified = RADAR.classify_record(
                {
                    "source_row": 1,
                    "keyword_raw": query,
                    "keyword_normalized": RADAR.normalize_search_term(query),
                    "search_frequency_rank": 1,
                    "top_products": [],
                    "quality_flags": [],
                },
                self.seeds,
                marketplace="US",
                week="2026-W30",
            )
            self.assertEqual(
                classified["stage_allocation"], RADAR.DISCOVERY_STAGE, query
            )
            self.assertFalse(classified["market_evidence_eligible"], query)
        for query in (
            "high-end smartphones 2026",
            "professional cameras 2025",
            "mainstream game consoles 2026",
            "electric vehicles 2026",
        ):
            self.assertEqual(RADAR.resolve_entities(query, self.seeds), [], query)

    def test_top3_consistent_role_overrides_lexical_channel(self) -> None:
        lexical_reverse = classified_record(
            "ray ban meta accessories",
            week="2026-W30",
            rank=10,
            titles=[
                "Ray-Ban Meta Smart Glasses",
                "Ray-Ban Meta AI Glasses",
                "Ray-Ban Meta Wayfarer Smart Glasses",
            ],
        )
        self.assertEqual(
            lexical_reverse["lexical_channel"], RADAR.REVERSE_CHANNEL
        )
        self.assertEqual(
            lexical_reverse["discovery_channel"], RADAR.DIRECT_CHANNEL
        )
        self.assertEqual(lexical_reverse["stage_allocation"], RADAR.ANCHOR_STAGE)

        lexical_direct = classified_record(
            "ray ban meta",
            week="2026-W30",
            rank=11,
            titles=[
                "Protective Case for Ray-Ban Meta",
                "Replacement Lenses Compatible with Ray-Ban Meta",
                "Charging Stand Accessory for Ray-Ban Meta",
            ],
        )
        self.assertEqual(lexical_direct["lexical_channel"], RADAR.DIRECT_CHANNEL)
        self.assertEqual(
            lexical_direct["discovery_channel"], RADAR.REVERSE_CHANNEL
        )
        self.assertEqual(
            lexical_direct["stage_allocation"], RADAR.ECOSYSTEM_STAGE
        )

    def test_ps5_digital_stand_is_accessory_but_stand_mixer_is_not(self) -> None:
        record = classified_record(
            "ps5 slim digital stand",
            week="2026-W30",
            rank=9,
            titles=[
                "Vertical Stand for PS5 Slim Digital Edition",
                "Cooling Stand PlayStation 5 Slim",
                "Display Stand for PS5 Slim Console",
            ],
        )
        self.assertEqual(record["lexical_channel"], RADAR.REVERSE_CHANNEL)
        self.assertEqual(record["discovery_channel"], RADAR.REVERSE_CHANNEL)
        self.assertEqual(record["stage_allocation"], RADAR.ECOSYSTEM_STAGE)
        self.assertEqual(
            [item["role"] for item in record["top_product_roles"]],
            ["ACCESSORY", "ACCESSORY", "ACCESSORY"],
        )
        self.assertEqual(
            RADAR._lexical_channel("stand mixers"), RADAR.DIRECT_CHANNEL
        )
        self.assertEqual(RADAR.resolve_entities("stand mixers", self.seeds), [])

    def test_mixed_top3_roles_create_channel_conflict(self) -> None:
        record = classified_record(
            "ray ban meta",
            week="2026-W30",
            rank=10,
            titles=[
                "Ray-Ban Meta Smart Glasses",
                "Protective Case for Ray-Ban Meta",
                "Ray-Ban Meta AI Glasses",
            ],
        )
        self.assertEqual(record["discovery_channel"], RADAR.NO_CHANNEL)
        self.assertEqual(record["stage_allocation"], RADAR.DISCOVERY_STAGE)
        self.assertIn("CHANNEL_CONFLICT", record["quality_flags"])

    def test_partial_top3_roles_do_not_override_lexical_channel(self) -> None:
        record = classified_record(
            "ray ban meta",
            week="2026-W30",
            rank=12,
            titles=[
                "Protective Case for Ray-Ban Meta",
                "Unrelated Product",
                "Another Unknown Product",
            ],
        )
        self.assertEqual(record["lexical_channel"], RADAR.DIRECT_CHANNEL)
        self.assertEqual(record["discovery_channel"], RADAR.DIRECT_CHANNEL)
        self.assertEqual(record["stage_allocation"], RADAR.ANCHOR_STAGE)
        self.assertIn("TOP3_ROLE_INCOMPLETE", record["quality_flags"])

    def test_provider_adapter_does_not_change_observation_identity(self) -> None:
        base = {
            "source_row": 1,
            "keyword_raw": "Ray-Ban Meta",
            "keyword_normalized": "ray ban meta",
            "search_frequency_rank": 1,
            "top_products": [],
            "quality_flags": [],
        }
        manual = RADAR.classify_record(
            base,
            self.seeds,
            marketplace="US",
            week="2026-W30",
            provider_adapter=RADAR.MANUAL_EXPORT_ADAPTER,
        )
        lingxing = RADAR.classify_record(
            base,
            self.seeds,
            marketplace="US",
            week="2026-W30",
            provider_adapter=RADAR.LINGXING_ERP_ADAPTER,
        )
        self.assertEqual(manual["observation_id"], lingxing["observation_id"])
        self.assertEqual(manual["independence_key"], lingxing["independence_key"])
        self.assertNotEqual(manual["provider_adapter"], lingxing["provider_adapter"])

    def test_every_record_has_one_mutually_exclusive_stage(self) -> None:
        cases = [
            classified_record("ray ban meta", week="2026-W30", rank=1),
            classified_record(
                "replacement lenses for ray ban meta", week="2026-W30", rank=2
            ),
            classified_record("camera accessories", week="2026-W30", rank=3),
        ]
        for record in cases:
            self.assertIn(
                record["stage_allocation"],
                {
                    RADAR.ANCHOR_STAGE,
                    RADAR.ECOSYSTEM_STAGE,
                    RADAR.DISCOVERY_STAGE,
                },
            )
            if record["stage_allocation"] == RADAR.ANCHOR_STAGE:
                self.assertEqual(record["discovery_channel"], RADAR.DIRECT_CHANNEL)
            elif record["stage_allocation"] == RADAR.ECOSYSTEM_STAGE:
                self.assertEqual(
                    record["discovery_channel"], RADAR.REVERSE_CHANNEL
                )
            else:
                self.assertEqual(record["discovery_channel"], RADAR.NO_CHANNEL)


class AbaWeeklyRadarTests(unittest.TestCase):
    def make_history(
        self,
        weeks: list[str],
        direct_names: list[str],
        reverse_names: list[str],
    ) -> list[dict]:
        result: list[dict] = []
        for week_index, week in enumerate(weeks):
            records: list[dict] = []
            source_row = 2
            for index, name in enumerate(direct_names):
                records.append(
                    classified_record(
                        f"{name} x{100 + index}",
                        week=week,
                        rank=10 + index,
                        source_row=source_row,
                    )
                )
                source_row += 1
            for index, name in enumerate(reverse_names):
                records.append(
                    classified_record(
                        f"protective case for {name} r{200 + index}",
                        week=week,
                        rank=100 + index,
                        source_row=source_row,
                    )
                )
                source_row += 1
            result.append(snapshot(week, records, suffix=str(week_index)))
        return result

    def test_three_of_four_repeat_and_six_plus_four_quota_without_padding(self) -> None:
        snapshots = self.make_history(
            ["2026-W28", "2026-W29", "2026-W30"],
            ["directbrand"] * 7,
            ["reversebrand"] * 5,
        )
        current = snapshots[-1]
        radar = RADAR.build_radar(
            current,
            snapshots[:-1],
            run_id="RUN-TEST-QUOTA",
            contract_path=Path("/definitely/missing/contract.json"),
        )
        self.assertEqual(radar["status"], "READY")
        self.assertEqual(len(radar["candidate_pool"]), 12)
        self.assertEqual(
            radar["shortlist_counts"], {"direct": 6, "reverse": 4, "total": 10}
        )
        self.assertEqual(
            [item["selected_channel"] for item in radar["shortlist"]].count(
                RADAR.DIRECT_CHANNEL
            ),
            6,
        )
        self.assertEqual(
            [item["selected_channel"] for item in radar["shortlist"]].count(
                RADAR.REVERSE_CHANNEL
            ),
            4,
        )

        sparse = self.make_history(
            ["2026-W28", "2026-W29", "2026-W30"],
            ["onlydirect"] * 2,
            ["onlyreverse"],
        )
        sparse_radar = RADAR.build_radar(
            sparse[-1],
            sparse[:-1],
            run_id="RUN-TEST-SPARSE",
            contract_path=Path("/definitely/missing/contract.json"),
        )
        self.assertEqual(
            sparse_radar["shortlist_counts"],
            {"direct": 2, "reverse": 1, "total": 3},
        )

    def test_two_of_four_is_new_candidate_with_failed_recurrence_label(self) -> None:
        snapshots = self.make_history(
            ["2026-W29", "2026-W30"], ["shortlived"], []
        )
        radar = RADAR.build_radar(
            snapshots[-1],
            snapshots[:-1],
            run_id="RUN-TEST-TWO-OF-FOUR",
            contract_path=Path("/definitely/missing/contract.json"),
        )
        self.assertEqual(len(radar["shortlist"]), 1)
        self.assertEqual(len(radar["candidate_pool"]), 1)
        self.assertEqual(
            radar["shortlist"][0]["recurrence_status"],
            "FAIL",
        )
        self.assertEqual(radar["shortlist"][0]["time_state"], "ABA_OBSERVED")

    def test_validation_ready_requires_verified_identity_and_recurrence(self) -> None:
        entity = {
            "entity_id": "verified-model-x1",
            "canonical_name": "Verified Model X1",
            "entity_type": "appliance",
            "resolution_status": "RESOLVED",
            "resolution_basis": "OFFICIAL_MODEL_TREE",
            "aliases": ["verified model x1"],
            "market_type": "AMAZON_NATIVE",
            "model_tree": {
                "tree_version": "1.0.0",
                "root_node_ids": ["verified-model-x1"],
                "nodes": [],
                "compatibility_dimensions": ["MODEL"],
                "resolution_notes": [],
            },
            "selected_model_node_ids": ["verified-model-x1"],
            "required_boundary_fields": [],
            "boundaries": {},
        }
        snapshots = []
        for week in ("2026-W28", "2026-W29", "2026-W30"):
            snapshots.append(
                snapshot(
                    week,
                    [
                        {
                            "observation_id": f"amazon_aba:US:{week}:verified-model-x1",
                            "search_frequency_rank": 1,
                            "discovery_channel": RADAR.DIRECT_CHANNEL,
                            "stage_allocation": RADAR.ANCHOR_STAGE,
                            "entities": [entity],
                        }
                    ],
                    suffix=week,
                )
            )
        radar = RADAR.build_radar(
            snapshots[-1],
            snapshots[:-1],
            run_id="RUN-TEST-VALIDATION-READY",
            contract_path=Path("/definitely/missing/contract.json"),
        )
        self.assertEqual(
            radar["candidate_pool"][0]["time_state"], "VALIDATION_READY"
        )

    def test_candidate_observation_refs_only_bind_current_snapshot(self) -> None:
        snapshots = self.make_history(
            ["2026-W28", "2026-W29", "2026-W30"], ["stablebrand"], []
        )
        radar = RADAR.build_radar(
            snapshots[-1],
            snapshots[:-1],
            run_id="RUN-TEST-CURRENT-OBSERVATIONS",
            contract_path=Path("/definitely/missing/contract.json"),
        )
        artifact = RADAR.project_candidate_artifact(snapshots[-1], radar)
        candidate = artifact["machine_candidates"][0]
        self.assertEqual(candidate["recurrence"]["distinct_matching_weeks"], 3)
        self.assertEqual(
            candidate["recurrence"]["matched_week_keys"],
            ["2026-W28", "2026-W29", "2026-W30"],
        )
        self.assertEqual(len(artifact["source_snapshots"]), 3)
        self.assertEqual(len(candidate["observation_refs"]), 1)
        self.assertIn("2026-07-26", candidate["observation_refs"][0])

    def test_first_week_candidate_is_allowed_and_labelled_new(self) -> None:
        current = self.make_history(
            ["2026-W30"], ["firstweek"], []
        )[0]
        radar = RADAR.build_radar(
            current,
            [],
            run_id="RUN-TEST-FIRST-WEEK",
            contract_path=Path("/definitely/missing/contract.json"),
        )
        self.assertEqual(radar["shortlist_counts"]["total"], 1)
        self.assertEqual(
            radar["shortlist"][0]["channels"][RADAR.DIRECT_CHANNEL][
                "weeks_observed"
            ],
            1,
        )
        self.assertEqual(radar["shortlist"][0]["recurrence_status"], "FAIL")

    def test_radar_requires_an_explicit_nonempty_run_id(self) -> None:
        current = self.make_history(
            ["2026-W30"], ["firstweek"], []
        )[0]
        with self.assertRaisesRegex(RADAR.RadarError, "run_id"):
            RADAR.build_radar(
                current,
                [],
                run_id="",
                contract_path=Path("/definitely/missing/contract.json"),
            )

    def test_candidate_pool_is_capped_at_thirty_before_shortlist(self) -> None:
        snapshots = self.make_history(
            ["2026-W28", "2026-W29", "2026-W30"],
            ["novabrand"] * 35,
            [],
        )
        radar = RADAR.build_radar(
            snapshots[-1],
            snapshots[:-1],
            run_id="RUN-TEST-CAP",
            contract_path=Path("/definitely/missing/contract.json"),
        )
        self.assertEqual(len(radar["candidate_pool"]), 30)
        self.assertEqual(radar["shortlist_counts"]["direct"], 6)
        self.assertEqual(radar["shortlist_counts"]["total"], 6)

    def test_fixture_resolution_never_beats_better_aba_rank(self) -> None:
        current = snapshot(
            "2026-W30",
            [
                classified_record(
                    "ray ban meta", week="2026-W30", rank=20, source_row=2
                ),
                classified_record(
                    "novabrand x900", week="2026-W30", rank=10, source_row=3
                ),
            ],
        )
        radar = RADAR.build_radar(
            current,
            [],
            run_id="RUN-TEST-FIXTURE-RANK",
            contract_path=Path("/definitely/missing/contract.json"),
        )
        self.assertEqual(
            [item["canonical_name"] for item in radar["candidate_pool"]],
            ["Novabrand X900", "Ray-Ban Meta Smart Glasses"],
        )

    def test_quarantined_current_week_does_not_enter_repeat_window(self) -> None:
        history = self.make_history(
            ["2026-W27", "2026-W28", "2026-W29"], ["stablebrand"], []
        )
        current_records = [
            classified_record("stablebrand x100", week="2026-W30", rank=1)
        ]
        current = snapshot(
            "2026-W30",
            current_records,
            status=RADAR.QUARANTINED_STATUS,
            suffix="quarantined",
        )
        radar = RADAR.build_radar(
            current,
            history,
            run_id="RUN-TEST-QUARANTINED-CURRENT",
            contract_path=Path("/definitely/missing/contract.json"),
        )
        self.assertEqual(radar["status"], "SNAPSHOT_NOT_ELIGIBLE")
        self.assertEqual(radar["shortlist"], [])

    def test_any_conflict_excludes_the_entire_week_from_recurrence(self) -> None:
        snapshots = self.make_history(
            ["2026-W27", "2026-W28", "2026-W29", "2026-W30"],
            ["stablebrand"],
            [],
        )
        conflict = snapshot(
            "2026-W28",
            [],
            status=RADAR.CONFLICT_STATUS,
            suffix="conflict",
        )
        radar = RADAR.build_radar(
            snapshots[-1],
            snapshots[:-1] + [conflict],
            run_id="RUN-TEST-CONFLICT",
            contract_path=Path("/definitely/missing/contract.json"),
        )
        candidate = radar["candidate_pool"][0]
        stats = candidate["channels"][RADAR.DIRECT_CHANNEL]
        self.assertEqual(
            stats["observed_weeks"],
            ["2026-W27", "2026-W29", "2026-W30"],
        )
        self.assertEqual(stats["weeks_observed"], 3)
        self.assertTrue(
            any(
                item["week"] == "2026-W28"
                and item["status"] == RADAR.MISSING_SNAPSHOT_STATUS
                for item in radar["missing_weeks"]
            )
        )

    def test_json_and_csv_artifacts_are_idempotent_and_parseable(self) -> None:
        snapshots = self.make_history(
            ["2026-W28", "2026-W29", "2026-W30"], ["stablebrand"], []
        )
        current = snapshots[-1]
        radar = RADAR.build_radar(
            current,
            snapshots[:-1],
            run_id="RUN-TEST-ARTIFACTS",
            contract_path=Path("/definitely/missing/contract.json"),
        )
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "run"
            first_paths = RADAR.write_radar_artifacts(current, radar, output)
            second_paths = RADAR.write_radar_artifacts(current, radar, output)
            self.assertEqual(
                [path.name for path in first_paths],
                [path.name for path in second_paths],
            )
            parsed = json.loads((output / "radar.json").read_text(encoding="utf-8"))
            self.assertEqual(parsed["radar_id"], radar["radar_id"])
            snapshot_document = json.loads(
                (output / "snapshot.json").read_text(encoding="utf-8")
            )
            self.assertEqual(snapshot_document["schema_version"], "1.0.0")
            self.assertEqual(
                snapshot_document["ingestion_state"], RADAR.ACCEPTED_STATUS
            )
            candidate_document = json.loads(
                (output / "anchor-candidates.json").read_text(encoding="utf-8")
            )
            self.assertEqual(candidate_document["machine_candidate_limit"], 30)
            self.assertEqual(
                candidate_document["review_batch"]["backfill_policy"],
                "DO_NOT_BACKFILL",
            )
            with (output / "shortlist.csv").open(
                "r", encoding="utf-8", newline=""
            ) as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 1)
            self.assertTrue((output / "artifact-manifest.json").is_file())
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o700)
            for artifact in first_paths:
                self.assertEqual(
                    stat.S_IMODE(artifact.stat().st_mode),
                    0o600,
                )

            with (output / "radar.json").open("a", encoding="utf-8") as handle:
                handle.write(" ")
            with self.assertRaisesRegex(RADAR.RadarError, "OUTPUT_CONFLICT"):
                RADAR.write_radar_artifacts(current, radar, output)

    def test_artifact_writer_never_clobbers_a_racing_target(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "private" / "radar.json"

            def create_racing_target(source: Path, destination: Path, **kwargs) -> None:
                del source, kwargs
                Path(destination).write_bytes(b"other-process")
                raise FileExistsError

            with mock.patch.object(
                RADAR.os,
                "link",
                side_effect=create_racing_target,
            ):
                with self.assertRaisesRegex(RADAR.RadarError, "OUTPUT_CONFLICT"):
                    RADAR._write_immutable(target, b"intended")
            self.assertEqual(target.read_bytes(), b"other-process")
            self.assertEqual(
                [item for item in target.parent.iterdir() if item.name != target.name],
                [],
            )


if __name__ == "__main__":
    unittest.main()
