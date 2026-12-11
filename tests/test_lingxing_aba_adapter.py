from __future__ import annotations

import base64
import gzip
import hashlib
import importlib.util
import io
import json
import stat
import sys
import tempfile
import unittest
import urllib.parse
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = (
    ROOT
    / "big-product-accessory-operator"
    / "scripts"
    / "fetch_lingxing_aba.py"
)
SPEC = importlib.util.spec_from_file_location(
    "fetch_lingxing_aba_under_test", MODULE_PATH
)
assert SPEC is not None and SPEC.loader is not None
ADAPTER = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = ADAPTER
SPEC.loader.exec_module(ADAPTER)


def make_zip(name: str, payload: bytes, *, compression: int = zipfile.ZIP_STORED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        archive.writestr(name, payload)
    return buffer.getvalue()


def make_provider_gzip(
    *,
    data_start_time: str = "2026-07-19",
    data_end_time: str = "2026-07-25",
) -> bytes:
    document = {
        "reportSpecification": {
            "reportType": "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT",
            "reportOptions": {"reportPeriod": "WEEK"},
            "dataStartTime": data_start_time,
            "dataEndTime": data_end_time,
            "marketplaceIds": ["ATVPDKIKX0DER"],
        },
        "dataByDepartmentAndSearchTerm": [
            {
                "departmentName": "Amazon.com",
                "searchTerm": "ray ban meta",
                "searchFrequencyRank": 100,
                "clickedAsin": "B000000001",
                "clickedItemName": "Ray-Ban Meta Smart Glasses",
                "clickShareRank": 1,
                "clickShare": 0.4,
                "conversionShare": 0.3,
            }
        ],
    }
    return gzip.compress(
        json.dumps(document, ensure_ascii=False).encode("utf-8"),
        mtime=0,
    )


class FakeTransport:
    def __init__(self, responses: list[ADAPTER.HttpResponse]) -> None:
        self.responses = list(responses)
        self.requests: list[dict] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
        max_response_bytes: int,
    ) -> ADAPTER.HttpResponse:
        self.requests.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
                "max_response_bytes": max_response_bytes,
            }
        )
        if not self.responses:
            raise AssertionError("unexpected HTTP request")
        response = self.responses.pop(0)
        if len(response.body) > max_response_bytes:
            raise ADAPTER.AdapterError("RESPONSE_TOO_LARGE", "fake size limit")
        return response


class FakeStreamingTransport(FakeTransport):
    def __init__(
        self,
        responses: list[ADAPTER.HttpResponse],
        download_payload: bytes,
    ) -> None:
        super().__init__(responses)
        self.download_payload = download_payload
        self.stream_requests: list[dict] = []

    def download_to_file(
        self,
        url: str,
        *,
        destination: Path,
        headers: dict[str, str],
        timeout: float,
        max_response_bytes: int,
    ) -> ADAPTER.StreamedDownload:
        self.stream_requests.append(
            {
                "url": url,
                "destination": destination,
                "headers": dict(headers),
                "timeout": timeout,
                "max_response_bytes": max_response_bytes,
            }
        )
        if len(self.download_payload) > max_response_bytes:
            raise ADAPTER.AdapterError(
                "RESPONSE_TOO_LARGE", "fake response exceeds limit"
            )
        destination.write_bytes(self.download_payload)
        destination.chmod(0o600)
        return ADAPTER.StreamedDownload(
            path=destination,
            sha256=hashlib.sha256(self.download_payload).hexdigest(),
            byte_size=len(self.download_payload),
            headers={"Content-Type": "application/octet-stream"},
            final_url=url,
        )


def json_response(value: dict, *, url: str) -> ADAPTER.HttpResponse:
    return ADAPTER.HttpResponse(
        status=200,
        headers={"Content-Type": "application/json"},
        body=json.dumps(value).encode("utf-8"),
        final_url=url,
    )


class LingxingSigningTests(unittest.TestCase):
    def test_canonical_text_includes_null_and_compact_collections(self) -> None:
        canonical = ADAPTER.canonical_signing_text(
            {
                "timestamp": 1720000000,
                "empty": "",
                "nested": {"z": 2, "a": [3, {"y": 1, "x": 0}]},
                "nullable": None,
                "access_token": "TOKEN",
            }
        )
        self.assertEqual(
            canonical,
            (
                'access_token=TOKEN&nested={"a":[3,{"x":0,"y":1}],"z":2}'
                "&nullable=null&timestamp=1720000000"
            ),
        )

    def test_signature_encrypts_uppercase_md5_with_app_id_key(self) -> None:
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        app_id = "1234567890ABCDEF"
        parameters = {
            "access_token": "TOKEN",
            "app_key": app_id,
            "country": "US",
            "data_start_time": "2026-07-20",
            "timestamp": 1720000000,
        }
        signature = ADAPTER.build_signature(parameters, app_id)
        decryptor = Cipher(
            algorithms.AES(app_id.encode("utf-8")), modes.ECB()
        ).decryptor()
        padded = decryptor.update(base64.b64decode(signature)) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        plaintext = unpadder.update(padded) + unpadder.finalize()
        expected = hashlib.md5(
            ADAPTER.canonical_signing_text(parameters).encode("utf-8")
        ).hexdigest().upper()
        self.assertEqual(plaintext.decode("ascii"), expected)
        self.assertEqual(
            signature,
            "C3RFoyyvkx4Iaz14pjMlvInIX/1ORHbtwkOENzsJVrNk5RzkEeVNUZ3Vn+NzgdT1",
        )

    def test_credential_repr_never_contains_credential_values(self) -> None:
        credentials = ADAPTER.LingxingCredentials(
            "1234567890ABCDEF", "SECRET-NOT-FOR-REPR"
        )
        rendered = repr(credentials)
        self.assertNotIn("1234567890ABCDEF", rendered)
        self.assertNotIn("SECRET-NOT-FOR-REPR", rendered)


class LingxingFetchTests(unittest.TestCase):
    def test_token_accepts_documented_integer_success_code(self) -> None:
        transport = FakeTransport(
            [
                json_response(
                    {"code": 200, "data": {"access_token": "ACCESS-TOKEN"}},
                    url=ADAPTER.API_HOST + ADAPTER.TOKEN_PATH,
                )
            ]
        )
        token = ADAPTER.request_access_token(
            ADAPTER.LingxingCredentials("1234567890ABCDEF", "APP-SECRET"),
            transport=transport,
            timeout=10,
        )
        self.assertEqual(token, "ACCESS-TOKEN")

    def test_streaming_gzip_flow_archives_provider_native_report(self) -> None:
        payload = make_provider_gzip()
        download_url = "https://downloads.example.test/native-report"
        transport = FakeStreamingTransport(
            [
                json_response(
                    {"code": "200", "data": {"access_token": "ACCESS-TOKEN"}},
                    url=ADAPTER.API_HOST + ADAPTER.TOKEN_PATH,
                ),
                json_response(
                    {
                        "code": 0,
                        "data": {
                            "url": download_url,
                            "data_start_time": "2026-07-19",
                            "report_period": "WEEK",
                            "country": "US",
                        },
                    },
                    url=ADAPTER.API_HOST + ADAPTER.ABA_REPORT_PATH,
                ),
            ],
            payload,
        )
        with tempfile.TemporaryDirectory() as temp:
            artifacts = ADAPTER.fetch_weekly_aba(
                country="US",
                data_start_time="2026-07-19",
                output_dir=Path(temp),
                environ={
                    ADAPTER.APP_ID_ENV: "1234567890ABCDEF",
                    ADAPTER.APP_SECRET_ENV: "APP-SECRET",
                },
                transport=transport,
                timestamp=1720000000,
                now=lambda: datetime(
                    2026, 7, 31, 0, 0, tzinfo=timezone.utc
                ),
            )
            self.assertEqual(len(transport.requests), 2)
            self.assertEqual(len(transport.stream_requests), 1)
            self.assertEqual(artifacts.zip_path, artifacts.report_path)
            self.assertTrue(artifacts.report_path.name.endswith(".json.gz"))
            self.assertEqual(artifacts.report_path.read_bytes(), payload)
            metadata = json.loads(
                artifacts.metadata_path.read_text(encoding="utf-8")
            )
            self.assertEqual(metadata["schema_version"], "1.1.0")
            self.assertNotIn("extracted_report", metadata)
            self.assertEqual(
                metadata["radar_input"]["representation"],
                "PROVIDER_NATIVE_GZIP_JSON",
            )
            self.assertEqual(
                metadata["archive"]["container_format"], "GZIP"
            )
            self.assertEqual(
                metadata["report_period"]["period_start"], "2026-07-19"
            )
            self.assertEqual(
                metadata["report_period"]["period_end"], "2026-07-25"
            )
            self.assertEqual(
                metadata["report_period"]["iso_week_key"], "2026-W30"
            )
            self.assertEqual(
                metadata["logical_payload"]["byte_size"],
                len(gzip.decompress(payload)),
            )
            self.assertEqual(
                stat.S_IMODE(artifacts.report_path.stat().st_mode), 0o600
            )

    def test_streaming_failures_leave_no_staging_partial(self) -> None:
        download_url = "https://downloads.example.test/native-report"

        class FaultingStreamingTransport(FakeTransport):
            def __init__(self, mode: str) -> None:
                super().__init__(
                    [
                        json_response(
                            {
                                "code": "200",
                                "data": {"access_token": "ACCESS-TOKEN"},
                            },
                            url=ADAPTER.API_HOST + ADAPTER.TOKEN_PATH,
                        ),
                        json_response(
                            {
                                "code": 0,
                                "data": {
                                    "url": download_url,
                                    "data_start_time": "2026-07-19",
                                    "report_period": "WEEK",
                                    "country": "US",
                                },
                            },
                            url=ADAPTER.API_HOST + ADAPTER.ABA_REPORT_PATH,
                        ),
                    ]
                )
                self.mode = mode

            def download_to_file(
                self,
                url: str,
                *,
                destination: Path,
                headers: dict[str, str],
                timeout: float,
                max_response_bytes: int,
            ) -> ADAPTER.StreamedDownload:
                del headers, timeout, max_response_bytes
                payload = make_provider_gzip()
                destination.write_bytes(payload)
                if self.mode == "raise_after_write":
                    raise ADAPTER.AdapterError("NETWORK_ERROR", "simulated failure")
                return ADAPTER.StreamedDownload(
                    path=(
                        destination.with_name("unexpected.partial")
                        if self.mode == "wrong_path"
                        else destination
                    ),
                    sha256=hashlib.sha256(payload).hexdigest(),
                    byte_size=len(payload),
                    headers={},
                    final_url=(
                        "http://downloads.example.test/native-report"
                        if self.mode == "insecure_final_url"
                        else url
                    ),
                )

        expected_codes = {
            "raise_after_write": "NETWORK_ERROR",
            "wrong_path": "OUTPUT_CONFLICT",
            "insecure_final_url": "INSECURE_DOWNLOAD_URL",
        }
        for mode, expected_code in expected_codes.items():
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                with self.assertRaises(ADAPTER.AdapterError) as raised:
                    ADAPTER.fetch_weekly_aba(
                        country="US",
                        data_start_time="2026-07-19",
                        output_dir=root,
                        environ={
                            ADAPTER.APP_ID_ENV: "1234567890ABCDEF",
                            ADAPTER.APP_SECRET_ENV: "APP-SECRET",
                        },
                        transport=FaultingStreamingTransport(mode),
                        timestamp=1720000000,
                    )
                self.assertEqual(raised.exception.code, expected_code)
                staging = root / "lingxing-aba" / ".staging"
                self.assertTrue(staging.is_dir())
                self.assertEqual(list(staging.iterdir()), [])

    def test_non_streaming_transport_rejects_provider_gzip(self) -> None:
        download_url = "https://downloads.example.test/native-report"
        payload = make_provider_gzip()
        transport = FakeTransport(
            [
                json_response(
                    {"code": "200", "data": {"access_token": "ACCESS-TOKEN"}},
                    url=ADAPTER.API_HOST + ADAPTER.TOKEN_PATH,
                ),
                json_response(
                    {
                        "code": 0,
                        "data": {
                            "url": download_url,
                            "data_start_time": "2026-07-19",
                            "report_period": "WEEK",
                            "country": "US",
                        },
                    },
                    url=ADAPTER.API_HOST + ADAPTER.ABA_REPORT_PATH,
                ),
                ADAPTER.HttpResponse(
                    status=200,
                    headers={"Content-Type": "application/gzip"},
                    body=payload,
                    final_url=download_url,
                ),
            ]
        )
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ADAPTER.AdapterError) as raised:
                ADAPTER.fetch_weekly_aba(
                    country="US",
                    data_start_time="2026-07-19",
                    output_dir=Path(temp),
                    environ={
                        ADAPTER.APP_ID_ENV: "1234567890ABCDEF",
                        ADAPTER.APP_SECRET_ENV: "APP-SECRET",
                    },
                    transport=transport,
                    timestamp=1720000000,
                )
        self.assertEqual(raised.exception.code, "STREAMING_REQUIRED")
        self.assertEqual(
            transport.requests[-1]["max_response_bytes"],
            ADAPTER.LEGACY_IN_MEMORY_LIMIT,
        )

    def test_injected_http_flow_archives_redacted_outputs(self) -> None:
        app_id = "1234567890ABCDEF"
        app_secret = "SECRET-NOT-FOR-DISK"
        access_token = "TOKEN-NOT-FOR-DISK"
        download_url = (
            "https://downloads.example.test/aba.zip?"
            "temporaryCredential=DOWNLOAD-NOT-FOR-DISK"
        )
        csv_payload = b"Search Term,Search Frequency Rank\\nray ban meta,1\\n"
        zip_payload = make_zip("exports/aba-week.csv", csv_payload)
        transport = FakeTransport(
            [
                json_response(
                    {"code": "200", "data": {"access_token": access_token}},
                    url=ADAPTER.API_HOST + ADAPTER.TOKEN_PATH,
                ),
                json_response(
                    {
                        "code": 0,
                        "data": {
                            "url": download_url,
                            "data_start_time": "2026-07-19",
                            "report_period": "WEEK",
                            "country": "US",
                        }
                    },
                    url=ADAPTER.API_HOST + ADAPTER.ABA_REPORT_PATH,
                ),
                ADAPTER.HttpResponse(
                    status=200,
                    headers={"Content-Type": "application/zip"},
                    body=zip_payload,
                    final_url=download_url,
                ),
            ]
        )
        with tempfile.TemporaryDirectory() as temp:
            artifacts = ADAPTER.fetch_weekly_aba(
                country="us",
                data_start_time="2026-07-19",
                output_dir=Path(temp),
                environ={
                    ADAPTER.APP_ID_ENV: app_id,
                    ADAPTER.APP_SECRET_ENV: app_secret,
                },
                transport=transport,
                timestamp=1720000000,
                now=lambda: datetime(2026, 7, 30, 0, 0, tzinfo=timezone.utc),
            )

            self.assertEqual(artifacts.report_path.read_bytes(), csv_payload)
            self.assertEqual(artifacts.zip_path.read_bytes(), zip_payload)
            self.assertEqual(len(transport.requests), 3)
            token_request, report_request, download_request = transport.requests
            self.assertEqual(token_request["method"], "POST")
            self.assertIn(b'name="appId"', token_request["body"])
            self.assertIn(app_id.encode(), token_request["body"])
            self.assertIn(app_secret.encode(), token_request["body"])

            self.assertEqual(report_request["headers"]["X-API-VERSION"], "2")
            self.assertEqual(
                json.loads(report_request["body"]),
                {"country": "US", "data_start_time": "2026-07-19"},
            )
            query = urllib.parse.parse_qs(
                urllib.parse.urlsplit(report_request["url"]).query
            )
            self.assertEqual(query["access_token"], [access_token])
            self.assertEqual(query["app_key"], [app_id])
            self.assertEqual(query["timestamp"], ["1720000000"])
            self.assertTrue(query["sign"][0])
            self.assertEqual(download_request["method"], "GET")

            metadata_text = artifacts.metadata_path.read_text(encoding="utf-8")
            stdout_safe = json.dumps(
                {
                    "zip_path": str(artifacts.zip_path),
                    "report_path": str(artifacts.report_path),
                    "metadata_path": str(artifacts.metadata_path),
                }
            )
            for sensitive in (
                app_id,
                app_secret,
                access_token,
                "DOWNLOAD-NOT-FOR-DISK",
            ):
                self.assertNotIn(sensitive, metadata_text)
                self.assertNotIn(sensitive, stdout_safe)
            metadata = json.loads(metadata_text)
            self.assertEqual(
                metadata["origin_system"],
                "amazon_brand_analytics_search_terms",
            )
            self.assertEqual(
                metadata["provider_adapter"], "lingxing_erp_openapi"
            )
            self.assertEqual(
                metadata["provider_response"]["download_url"]["query"],
                "[REDACTED]",
            )
            self.assertEqual(
                metadata["provider_response"]["download_url"]["path"],
                "[REDACTED]",
            )
            self.assertEqual(
                metadata["archive"]["sha256"],
                hashlib.sha256(zip_payload).hexdigest(),
            )
            self.assertEqual(
                stat.S_IMODE(artifacts.zip_path.stat().st_mode), 0o600
            )
            self.assertEqual(
                stat.S_IMODE(artifacts.report_path.stat().st_mode), 0o600
            )
            self.assertEqual(
                stat.S_IMODE(artifacts.metadata_path.stat().st_mode), 0o600
            )
            self.assertEqual(
                stat.S_IMODE(artifacts.zip_path.parent.stat().st_mode), 0o700
            )

    def test_non_https_download_is_rejected_before_download(self) -> None:
        transport = FakeTransport([])
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER.download_report_zip(
                "http://downloads.example.test/aba.zip",
                transport=transport,
                timeout=10,
                max_download_bytes=1024,
            )
        self.assertEqual(raised.exception.code, "INSECURE_DOWNLOAD_URL")
        self.assertEqual(transport.requests, [])

    def test_private_download_targets_are_rejected_before_download(self) -> None:
        for url in (
            "https://127.0.0.1/aba.zip",
            "https://[::1]/aba.zip",
            "https://localhost/aba.zip",
        ):
            with self.subTest(url=url):
                transport = FakeTransport([])
                with self.assertRaises(ADAPTER.AdapterError):
                    ADAPTER.download_report_zip(
                        url,
                        transport=transport,
                        timeout=10,
                        max_download_bytes=1024,
                    )
                self.assertEqual(transport.requests, [])

    def test_dns_resolutions_must_all_be_public(self) -> None:
        parsed = urllib.parse.urlsplit("https://downloads.example.test/aba.zip")

        def private_resolver(*args, **kwargs):
            del args, kwargs
            return [
                (
                    ADAPTER.socket.AF_INET,
                    ADAPTER.socket.SOCK_STREAM,
                    6,
                    "",
                    ("10.0.0.8", 443),
                )
            ]

        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER._require_public_download_target(
                parsed, resolver=private_resolver, trusted_resolver=None
            )
        self.assertEqual(raised.exception.code, "UNSAFE_DOWNLOAD_HOST")

    def test_fake_ip_resolution_falls_back_to_the_trusted_resolver(self) -> None:
        parsed = urllib.parse.urlsplit("https://openapi.example.test/aba.zip")
        trusted_calls: list[tuple[str, int]] = []

        def fake_ip_resolver(*args, **kwargs):
            del args, kwargs
            return [
                (
                    ADAPTER.socket.AF_INET,
                    ADAPTER.socket.SOCK_STREAM,
                    6,
                    "",
                    ("198.18.0.94", 443),
                )
            ]

        def trusted_resolver(hostname, port, **kwargs):
            del kwargs
            trusted_calls.append((hostname, port))
            return [
                (
                    ADAPTER.socket.AF_INET,
                    ADAPTER.socket.SOCK_STREAM,
                    ADAPTER.socket.IPPROTO_TCP,
                    "",
                    ("8.8.4.4", 443),
                )
            ]

        validated = ADAPTER._require_public_download_target(
            parsed,
            resolver=fake_ip_resolver,
            trusted_resolver=trusted_resolver,
        )

        self.assertEqual(trusted_calls, [("openapi.example.test", 443)])
        self.assertEqual([entry[3] for entry in validated], [("8.8.4.4", 443)])

    def test_trusted_resolver_answers_are_validated_too(self) -> None:
        parsed = urllib.parse.urlsplit("https://openapi.example.test/aba.zip")

        def fake_ip_resolver(*args, **kwargs):
            del args, kwargs
            return [
                (
                    ADAPTER.socket.AF_INET,
                    ADAPTER.socket.SOCK_STREAM,
                    6,
                    "",
                    ("198.18.0.94", 443),
                )
            ]

        def private_trusted_resolver(*args, **kwargs):
            del args, kwargs
            return [
                (
                    ADAPTER.socket.AF_INET,
                    ADAPTER.socket.SOCK_STREAM,
                    ADAPTER.socket.IPPROTO_TCP,
                    "",
                    ("10.0.0.8", 443),
                )
            ]

        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER._require_public_download_target(
                parsed,
                resolver=fake_ip_resolver,
                trusted_resolver=private_trusted_resolver,
            )
        self.assertEqual(raised.exception.code, "UNSAFE_DOWNLOAD_HOST")

    def test_public_system_resolution_skips_the_trusted_resolver(self) -> None:
        parsed = urllib.parse.urlsplit("https://openapi.example.test/aba.zip")

        def public_resolver(*args, **kwargs):
            del args, kwargs
            return [
                (
                    ADAPTER.socket.AF_INET,
                    ADAPTER.socket.SOCK_STREAM,
                    6,
                    "",
                    ("8.8.4.4", 443),
                )
            ]

        def unexpected_trusted_resolver(*args, **kwargs):
            del args, kwargs
            raise AssertionError("trusted resolver must not be consulted")

        validated = ADAPTER._require_public_download_target(
            parsed,
            resolver=public_resolver,
            trusted_resolver=unexpected_trusted_resolver,
        )
        self.assertEqual([entry[3] for entry in validated], [("8.8.4.4", 443)])

    def test_transport_pins_the_single_validated_dns_result(self) -> None:
        resolver_calls = 0
        connection_arguments: list[dict] = []

        def rebinding_resolver(*args, **kwargs):
            nonlocal resolver_calls
            del args, kwargs
            resolver_calls += 1
            address = "1.1.1.1" if resolver_calls == 1 else "127.0.0.1"
            return [
                (
                    ADAPTER.socket.AF_INET,
                    ADAPTER.socket.SOCK_STREAM,
                    ADAPTER.socket.IPPROTO_TCP,
                    "",
                    (address, 443),
                )
            ]

        class FakeResponse:
            status = 200
            headers = {"Content-Length": "2"}

            def read(self, limit: int) -> bytes:
                self.limit = limit
                return b"{}"

        class FakeConnection:
            def request(self, method, target, *, body, headers):
                self.request_arguments = {
                    "method": method,
                    "target": target,
                    "body": body,
                    "headers": headers,
                }

            def getresponse(self):
                return FakeResponse()

            def close(self):
                self.closed = True

        def connection_factory(host, port, **kwargs):
            connection_arguments.append(
                {
                    "host": host,
                    "port": port,
                    **kwargs,
                }
            )
            return FakeConnection()

        transport = ADAPTER.UrllibTransport(
            resolver=rebinding_resolver,
            connection_factory=connection_factory,
        )
        response = transport.request(
            "GET",
            "https://downloads.example.test/aba.zip?token=redacted",
            headers={},
            body=None,
            timeout=10,
            max_response_bytes=1024,
        )

        self.assertEqual(response.body, b"{}")
        self.assertEqual(resolver_calls, 1)
        self.assertEqual(
            connection_arguments[0]["resolved_addresses"],
            (
                (
                    ADAPTER.socket.AF_INET,
                    ADAPTER.socket.SOCK_STREAM,
                    ADAPTER.socket.IPPROTO_TCP,
                    ("1.1.1.1", 443),
                ),
            ),
        )

    def test_pinned_connection_uses_original_hostname_for_tls(self) -> None:
        class FakeSocket:
            def settimeout(self, timeout):
                self.timeout = timeout

            def connect(self, address):
                self.address = address

            def close(self):
                self.closed = True

        class FakeContext:
            verify_mode = ADAPTER.ssl.CERT_REQUIRED
            check_hostname = True

            def wrap_socket(self, raw_socket, *, server_hostname):
                self.raw_socket = raw_socket
                self.server_hostname = server_hostname
                return object()

        raw_socket = FakeSocket()
        context = FakeContext()
        connection = ADAPTER._PinnedHTTPSConnection(
            "downloads.example.test.",
            443,
            resolved_addresses=(
                (
                    ADAPTER.socket.AF_INET,
                    ADAPTER.socket.SOCK_STREAM,
                    ADAPTER.socket.IPPROTO_TCP,
                    ("1.1.1.1", 443),
                ),
            ),
            context=context,
            timeout=10,
        )
        with mock.patch.object(
            ADAPTER.socket, "socket", return_value=raw_socket
        ):
            connection.connect()
        self.assertEqual(raw_socket.address, ("1.1.1.1", 443))
        self.assertEqual(context.server_hostname, "downloads.example.test")
        self.assertIsNot(connection.sock, context.raw_socket)

    def test_transport_rejects_unverified_tls_context(self) -> None:
        context = ADAPTER.ssl.SSLContext(ADAPTER.ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ADAPTER.ssl.CERT_NONE
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER.UrllibTransport(ssl_context=context)
        self.assertEqual(raised.exception.code, "UNSAFE_TLS_CONTEXT")

    def test_invalid_content_length_does_not_chain_remote_value(self) -> None:
        sensitive_header = "TOKEN-IN-REMOTE-HEADER"

        def resolver(*args, **kwargs):
            del args, kwargs
            return [
                (
                    ADAPTER.socket.AF_INET,
                    ADAPTER.socket.SOCK_STREAM,
                    ADAPTER.socket.IPPROTO_TCP,
                    "",
                    ("1.1.1.1", 443),
                )
            ]

        class FakeResponse:
            status = 200
            headers = {"Content-Length": sensitive_header}

        class FakeConnection:
            def request(self, method, target, *, body, headers):
                del method, target, body, headers

            def getresponse(self):
                return FakeResponse()

            def close(self):
                pass

        transport = ADAPTER.UrllibTransport(
            resolver=resolver,
            connection_factory=lambda *args, **kwargs: FakeConnection(),
        )
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            transport.request(
                "GET",
                "https://downloads.example.test/aba.zip",
                headers={},
                body=None,
                timeout=10,
                max_response_bytes=1024,
            )
        self.assertEqual(raised.exception.code, "INVALID_CONTENT_LENGTH")
        self.assertIsNone(raised.exception.__cause__)
        self.assertNotIn(sensitive_header, str(raised.exception))

    def test_token_application_error_fails_closed_without_remote_message(self) -> None:
        app_secret = "SECRET-ECHOED-BY-REMOTE"
        token_echo = "TOKEN-ECHOED-BY-REMOTE"
        invalid_codes = (
            401,
            True,
            False,
            200.0,
            " 200",
            "200 ",
            "+200",
            "0200",
            "",
            " ",
            None,
        )
        for code in invalid_codes:
            with self.subTest(code=code):
                transport = FakeTransport(
                    [
                        json_response(
                            {
                                "code": code,
                                "message": (
                                    f"bad secret {app_secret} and token {token_echo}"
                                ),
                                "data": {"access_token": token_echo},
                            },
                            url=ADAPTER.API_HOST + ADAPTER.TOKEN_PATH,
                        )
                    ]
                )
                credentials = ADAPTER.LingxingCredentials(
                    "1234567890ABCDEF", app_secret
                )
                with self.assertRaises(ADAPTER.AdapterError) as raised:
                    ADAPTER.request_access_token(
                        credentials, transport=transport, timeout=10
                    )
                self.assertEqual(
                    raised.exception.code, "REMOTE_APPLICATION_ERROR"
                )
                self.assertNotIn(app_secret, raised.exception.message)
                self.assertNotIn(token_echo, raised.exception.message)
                self.assertNotIn("bad secret", raised.exception.message)
                self.assertEqual(len(transport.requests), 1)

    def test_token_value_must_be_nonempty_and_unpadded(self) -> None:
        for token_value in ("", " ", " ACCESS-TOKEN", "ACCESS-TOKEN ", None, 123):
            with self.subTest(token_value=token_value):
                transport = FakeTransport(
                    [
                        json_response(
                            {
                                "code": "200",
                                "data": {"access_token": token_value},
                            },
                            url=ADAPTER.API_HOST + ADAPTER.TOKEN_PATH,
                        )
                    ]
                )
                with self.assertRaises(ADAPTER.AdapterError) as raised:
                    ADAPTER.request_access_token(
                        ADAPTER.LingxingCredentials(
                            "1234567890ABCDEF", "APP-SECRET"
                        ),
                        transport=transport,
                        timeout=10,
                    )
                self.assertEqual(raised.exception.code, "MISSING_ACCESS_TOKEN")

    def test_aba_application_error_requires_integer_zero_and_stays_redacted(self) -> None:
        access_token = "SENSITIVE-ACCESS-TOKEN"
        app_secret = "SENSITIVE-APP-SECRET"
        for code in (False, True, 0.0, "0", " 0", 500, "500", "", " ", None):
            with self.subTest(code=code):
                transport = FakeTransport(
                    [
                        json_response(
                            {
                                "code": code,
                                "message": f"echo {access_token} {app_secret}",
                                "data": {
                                    "url": (
                                        "https://downloads.example.test/"
                                        "should-not-run.zip"
                                    )
                                },
                            },
                            url=ADAPTER.API_HOST + ADAPTER.ABA_REPORT_PATH,
                        )
                    ]
                )
                credentials = ADAPTER.LingxingCredentials(
                    "1234567890ABCDEF", app_secret
                )
                with self.assertRaises(ADAPTER.AdapterError) as raised:
                    ADAPTER.request_aba_report(
                        credentials,
                        access_token,
                        country="US",
                        data_start_time="2026-07-19",
                        transport=transport,
                        timeout=10,
                        timestamp=1720000000,
                    )
                self.assertEqual(
                    raised.exception.code, "REMOTE_APPLICATION_ERROR"
                )
                self.assertNotIn(access_token, raised.exception.message)
                self.assertNotIn(app_secret, raised.exception.message)
                self.assertNotIn("echo", raised.exception.message)
                self.assertEqual(len(transport.requests), 1)

    def test_live_shape_aba_code_500_without_url_fails_closed(self) -> None:
        transport = FakeTransport(
            [
                json_response(
                    {
                        "code": 500,
                        "message": "provider diagnostic must stay redacted",
                        "data": {},
                    },
                    url=ADAPTER.API_HOST + ADAPTER.ABA_REPORT_PATH,
                )
            ]
        )
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER.request_aba_report(
                ADAPTER.LingxingCredentials(
                    "1234567890ABCDEF", "APP-SECRET"
                ),
                "ACCESS-TOKEN",
                country="US",
                data_start_time="2026-07-19",
                transport=transport,
                timeout=10,
                timestamp=1720000000,
            )
        self.assertEqual(raised.exception.code, "REMOTE_APPLICATION_ERROR")
        self.assertNotIn("provider diagnostic", raised.exception.message)
        self.assertEqual(len(transport.requests), 1)

    def test_weekly_report_request_requires_the_sunday_report_date(self) -> None:
        transport = FakeTransport([])
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER.request_aba_report(
                ADAPTER.LingxingCredentials(
                    "1234567890ABCDEF", "APP-SECRET"
                ),
                "ACCESS-TOKEN",
                country="US",
                data_start_time="2026-07-20",
                transport=transport,
                timeout=10,
                timestamp=1720000000,
            )
        self.assertEqual(raised.exception.code, "INVALID_DATA_START_TIME")
        self.assertEqual(transport.requests, [])

    def test_aba_response_metadata_must_match_the_requested_week(self) -> None:
        base_data = {
            "url": "https://downloads.example.test/aba.zip",
            "country": "US",
            "data_start_time": "2026-07-19",
            "report_period": "WEEK",
        }
        cases = (
            ("report_period", None, "UNEXPECTED_REPORT_PERIOD"),
            ("report_period", "week", "UNEXPECTED_REPORT_PERIOD"),
            ("country", "CA", "REPORT_COUNTRY_MISMATCH"),
            ("country", "us", "REPORT_COUNTRY_MISMATCH"),
            ("data_start_time", "2026-07-12", "REPORT_PERIOD_MISMATCH"),
        )
        for field, replacement, expected_code in cases:
            with self.subTest(field=field):
                data = dict(base_data)
                if replacement is None:
                    data.pop(field)
                else:
                    data[field] = replacement
                transport = FakeTransport(
                    [
                        json_response(
                            {"code": 0, "data": data},
                            url=ADAPTER.API_HOST + ADAPTER.ABA_REPORT_PATH,
                        )
                    ]
                )
                with self.assertRaises(ADAPTER.AdapterError) as raised:
                    ADAPTER.request_aba_report(
                        ADAPTER.LingxingCredentials(
                            "1234567890ABCDEF", "APP-SECRET"
                        ),
                        "ACCESS-TOKEN",
                        country="US",
                        data_start_time="2026-07-19",
                        transport=transport,
                        timeout=10,
                        timestamp=1720000000,
                    )
                self.assertEqual(raised.exception.code, expected_code)

    def test_radar_week_must_match_lingxing_start_date_and_cadence(self) -> None:
        metadata = {
            "retrieved_at": "2026-07-30T00:00:00+00:00",
            "request": {
                "country": "US",
                "data_start_time": "2026-07-19",
                "report_period": "WEEK",
            },
            "provider_response": {
                "country": "US",
                "data_start_time": "2026-07-19",
                "report_period": "WEEK",
            },
        }
        artifacts = ADAPTER.DownloadArtifacts(
            zip_path=Path("/missing/report.zip"),
            report_path=Path("/missing/report.csv"),
            metadata_path=Path("/missing/metadata.json"),
            zip_sha256="0" * 64,
            report_sha256="1" * 64,
            metadata=metadata,
        )
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER.run_radar(
                artifacts,
                week="2026-W31",
                marketplace="US",
                output_dir=Path("/missing/output"),
                history_dir=None,
                full_export_declared=False,
                run_id="RUN-PERIOD-MISMATCH",
            )
        self.assertEqual(raised.exception.code, "REPORT_PERIOD_MISMATCH")

        invalid_cadence = json.loads(json.dumps(metadata))
        invalid_cadence["provider_response"]["report_period"] = "MONTH"
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER.run_radar(
                ADAPTER.DownloadArtifacts(
                    zip_path=artifacts.zip_path,
                    report_path=artifacts.report_path,
                    metadata_path=artifacts.metadata_path,
                    zip_sha256=artifacts.zip_sha256,
                    report_sha256=artifacts.report_sha256,
                    metadata=invalid_cadence,
                ),
                week="2026-W30",
                marketplace="US",
                output_dir=Path("/missing/output"),
                history_dir=None,
                full_export_declared=False,
                run_id="RUN-CADENCE-MISMATCH",
            )
        self.assertEqual(raised.exception.code, "UNEXPECTED_REPORT_PERIOD")

    def test_radar_uses_immutable_lingxing_metadata_as_period_binding(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            zip_payload = make_zip(
                "aba.csv",
                b"Search Term,Search Frequency Rank\nray ban meta,1\n",
            )
            artifacts = ADAPTER.archive_report(
                zip_payload,
                output_dir=root / "provider",
                country="US",
                data_start_time="2026-07-19",
                report_response={
                    "url": "https://downloads.example.test/aba.zip",
                    "country": "US",
                    "data_start_time": "2026-07-19",
                    "report_period": "WEEK",
                },
                retrieved_at="2026-07-30T00:00:00+00:00",
                max_extracted_bytes=1024 * 1024,
            )
            result = ADAPTER.run_radar(
                artifacts,
                week="2026-W30",
                marketplace="US",
                output_dir=root / "radar",
                history_dir=None,
                full_export_declared=True,
                run_id="RUN-LINGXING-PERIOD-BINDING",
            )
            self.assertEqual(result["status"], "COMPLETED")
            snapshot = json.loads(
                (root / "radar" / "snapshot.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                snapshot["report_period"]["binding_source"],
                "PROVIDER_METADATA",
            )
            self.assertEqual(
                snapshot["report_period"]["binding_sha256"],
                hashlib.sha256(artifacts.metadata_path.read_bytes()).hexdigest(),
            )
            self.assertEqual(
                snapshot["report_period"]["period_start"], "2026-07-19"
            )
            self.assertEqual(
                snapshot["report_period"]["period_end"], "2026-07-25"
            )

    def test_download_size_limit_is_enforced_by_transport_contract(self) -> None:
        transport = FakeTransport(
            [
                ADAPTER.HttpResponse(
                    status=200,
                    headers={},
                    body=b"x" * 11,
                    final_url="https://downloads.example.test/aba.zip",
                )
            ]
        )
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER.download_report_zip(
                "https://downloads.example.test/aba.zip",
                transport=transport,
                timeout=10,
                max_download_bytes=10,
            )
        self.assertEqual(raised.exception.code, "RESPONSE_TOO_LARGE")

    def test_size_limits_cannot_exceed_hard_caps(self) -> None:
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER.download_report_zip(
                "https://downloads.example.test/aba.zip",
                transport=FakeTransport([]),
                timeout=10,
                max_download_bytes=ADAPTER.HARD_DOWNLOAD_LIMIT + 1,
            )
        self.assertEqual(raised.exception.code, "SIZE_LIMIT_TOO_HIGH")

    def test_streaming_transport_writes_bounded_file_and_sha(self) -> None:
        payload = b"streamed-provider-report"
        resolver_calls: list[tuple] = []

        def resolver(host, port, *, type):
            resolver_calls.append((host, port, type))
            return [
                (
                    2,
                    1,
                    6,
                    "",
                    ("93.184.216.34", port),
                )
            ]

        class FakeResponse:
            status = 200
            headers = {"Content-Length": str(len(payload))}

            def __init__(self):
                self.offset = 0

            def read(self, amount):
                chunk = payload[self.offset : self.offset + min(amount, 5)]
                self.offset += len(chunk)
                return chunk

        class FakeConnection:
            def request(self, method, target, body=None, headers=None):
                self.method = method

            def getresponse(self):
                return FakeResponse()

            def close(self):
                pass

        transport = ADAPTER.UrllibTransport(
            resolver=resolver,
            connection_factory=lambda *args, **kwargs: FakeConnection(),
        )
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "report.partial"
            result = transport.download_to_file(
                "https://downloads.example.test/report",
                destination=destination,
                headers={"Accept-Encoding": "identity"},
                timeout=10,
                max_response_bytes=1024,
            )
            self.assertEqual(destination.read_bytes(), payload)
            self.assertEqual(
                result.sha256, hashlib.sha256(payload).hexdigest()
            )
            self.assertEqual(result.byte_size, len(payload))
            self.assertEqual(len(resolver_calls), 1)
            self.assertEqual(
                stat.S_IMODE(destination.stat().st_mode), 0o600
            )

    def test_streaming_transport_rejects_oversize_before_write(self) -> None:
        class FakeResponse:
            status = 200
            headers = {"Content-Length": "100"}

            def read(self, amount):
                raise AssertionError("oversize body must not be read")

        class FakeConnection:
            def request(self, method, target, body=None, headers=None):
                pass

            def getresponse(self):
                return FakeResponse()

            def close(self):
                pass

        transport = ADAPTER.UrllibTransport(
            resolver=lambda host, port, *, type: [
                (2, 1, 6, "", ("93.184.216.34", port))
            ],
            connection_factory=lambda *args, **kwargs: FakeConnection(),
        )
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "report.partial"
            with self.assertRaises(ADAPTER.AdapterError) as raised:
                transport.download_to_file(
                    "https://downloads.example.test/report",
                    destination=destination,
                    headers={"Accept-Encoding": "identity"},
                    timeout=10,
                    max_response_bytes=10,
                )
            self.assertEqual(raised.exception.code, "RESPONSE_TOO_LARGE")
            self.assertFalse(destination.exists())

    def test_provider_gzip_integrity_period_and_logical_cap_fail_closed(self) -> None:
        cases = (
            (
                "truncated",
                make_provider_gzip()[:-4],
                ADAPTER.HARD_EXTRACTED_LIMIT,
                "INVALID_GZIP",
            ),
            (
                "wrong_end",
                make_provider_gzip(data_end_time="2026-07-26"),
                ADAPTER.HARD_EXTRACTED_LIMIT,
                "REPORT_PERIOD_MISMATCH",
            ),
            (
                "logical_cap",
                make_provider_gzip(),
                10,
                "EXTRACTED_FILE_TOO_LARGE",
            ),
        )
        for name, payload, limit, expected_code in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "report.json.gz"
                path.write_bytes(payload)
                with self.assertRaises(ADAPTER.AdapterError) as raised:
                    ADAPTER._validate_provider_gzip_report(
                        path,
                        country="US",
                        data_start_time="2026-07-19",
                        max_logical_bytes=limit,
                    )
                self.assertEqual(raised.exception.code, expected_code)

    def test_provider_gzip_compression_ratio_is_enforced_while_streaming(self) -> None:
        logical = (
            b'{"reportSpecification":{},'
            b'"dataByDepartmentAndSearchTerm":[],'
            b'"padding":"'
            + (b"A" * 500_000)
            + b'"}'
        )
        payload = gzip.compress(logical, compresslevel=9, mtime=0)
        self.assertGreater(
            len(logical),
            len(payload) * ADAPTER.MAX_COMPRESSION_RATIO,
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "ratio-bomb.json.gz"
            path.write_bytes(payload)
            with self.assertRaises(ADAPTER.AdapterError) as raised:
                ADAPTER._validate_provider_gzip_report(
                    path,
                    country="US",
                    data_start_time="2026-07-19",
                    max_logical_bytes=ADAPTER.HARD_EXTRACTED_LIMIT,
                )
        self.assertEqual(
            raised.exception.code,
            "SUSPICIOUS_COMPRESSION_RATIO",
        )


class LingxingArchiveSafetyTests(unittest.TestCase):
    def test_immutable_writer_never_clobbers_racing_target(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "artifact.json"

            def create_racing_target(source: Path, destination: Path) -> None:
                del source
                Path(destination).write_bytes(b"other-process")
                raise FileExistsError

            with mock.patch.object(
                ADAPTER.os,
                "link",
                side_effect=create_racing_target,
            ):
                with self.assertRaises(ADAPTER.AdapterError) as raised:
                    ADAPTER._write_immutable(target, b"intended-payload")
            self.assertEqual(raised.exception.code, "OUTPUT_CONFLICT")
            self.assertEqual(target.read_bytes(), b"other-process")
            self.assertEqual(
                [item for item in target.parent.iterdir() if item.name != target.name],
                [],
            )

    def test_legacy_extracted_limit_is_capped_below_logical_gzip_limit(self) -> None:
        payload = make_zip("report.csv", b"a,b\n1,2\n")
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER._safe_report_member(
                payload,
                max_extracted_bytes=ADAPTER.LEGACY_IN_MEMORY_LIMIT + 1,
            )
        self.assertEqual(raised.exception.code, "SIZE_LIMIT_TOO_HIGH")

    def test_same_zip_reuses_payload_but_keeps_retrieval_events(self) -> None:
        payload = make_zip("report.csv", b"a,b\\n1,2\\n")
        response = {
            "url": "https://downloads.example.test/private/report.zip?token=x",
            "country": "US",
            "data_start_time": "2026-07-19",
            "report_period": "WEEK",
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = ADAPTER.archive_report(
                payload,
                output_dir=root,
                country="US",
                data_start_time="2026-07-19",
                report_response=response,
                retrieved_at="2026-07-30T00:00:00+00:00",
                max_extracted_bytes=1024,
            )
            second = ADAPTER.archive_report(
                payload,
                output_dir=root,
                country="US",
                data_start_time="2026-07-19",
                report_response=response,
                retrieved_at="2026-07-30T01:00:00+00:00",
                max_extracted_bytes=1024,
            )
            self.assertEqual(first.zip_path, second.zip_path)
            self.assertEqual(first.report_path, second.report_path)
            self.assertNotEqual(first.metadata_path, second.metadata_path)
            self.assertTrue(first.metadata_path.is_file())
            self.assertTrue(second.metadata_path.is_file())

    def test_zip_slip_is_rejected(self) -> None:
        payload = make_zip("../escape.csv", b"a,b\\n1,2\\n")
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER._safe_report_member(payload, max_extracted_bytes=1024)
        self.assertEqual(raised.exception.code, "ZIP_SLIP")

    def test_exactly_one_csv_or_xlsx_is_required(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("first.csv", "a,b\\n")
            archive.writestr("second.xlsx", b"not-an-xlsx")
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER._safe_report_member(
                buffer.getvalue(), max_extracted_bytes=1024
            )
        self.assertEqual(raised.exception.code, "ZIP_FILE_COUNT")

    def test_non_report_extension_is_rejected(self) -> None:
        payload = make_zip("readme.txt", b"not a report")
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER._safe_report_member(payload, max_extracted_bytes=1024)
        self.assertEqual(raised.exception.code, "UNSUPPORTED_REPORT_FILE")

    def test_mislabeled_csv_and_xlsx_are_rejected(self) -> None:
        for name, content in (
            ("bad.csv", b"\xff\xff"),
            ("bad.xlsx", b"not-an-xlsx"),
        ):
            with self.subTest(name=name):
                payload = make_zip(name, content)
                with self.assertRaises(ADAPTER.AdapterError) as raised:
                    ADAPTER._safe_report_member(
                        payload, max_extracted_bytes=1024
                    )
                self.assertEqual(
                    raised.exception.code, "INVALID_REPORT_CONTENT"
                )

    def test_xlsx_member_count_is_bounded(self) -> None:
        workbook = io.BytesIO()
        with zipfile.ZipFile(workbook, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("xl/workbook.xml", "<workbook/>")
            for index in range(ADAPTER.MAX_XLSX_ENTRIES - 1):
                archive.writestr(f"xl/worksheets/sheet-{index}.xml", "<sheet/>")
        payload = make_zip("report.xlsx", workbook.getvalue())
        with self.assertRaises(ADAPTER.AdapterError) as raised:
            ADAPTER._safe_report_member(
                payload, max_extracted_bytes=1024 * 1024
            )
        self.assertEqual(raised.exception.code, "XLSX_TOO_MANY_ENTRIES")


if __name__ == "__main__":
    unittest.main()
