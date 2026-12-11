#!/usr/bin/env python3
"""Fetch a weekly Amazon ABA report through the LingXing ERP OpenAPI.

Credentials are accepted only from ``LINGXING_APP_ID`` and
``LINGXING_APP_SECRET``.  The adapter never writes credentials or access tokens
to disk and emits only redacted request metadata.
"""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import http.client
import importlib.util
import inspect
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import sys
import time
import urllib.parse
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping, Protocol, Sequence


API_HOST = "https://openapi.lingxing.com"
# Trusted DoH endpoints, dialled by IP literal so this fallback needs no system
# DNS. Both present certificates carrying their own IP in a subjectAltName, so
# hostname verification still applies. Used only when the local resolver
# answers with non-global addresses (a proxy running in fake-IP mode).
TRUSTED_DOH_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("223.5.5.5", "/resolve"),
    ("1.12.12.12", "/dns-query"),
)
TRUSTED_DOH_TIMEOUT_SECONDS = 10.0
TRUSTED_DOH_MAX_RESPONSE_BYTES = 65536
TOKEN_PATH = "/api/auth-server/oauth/access-token"
ABA_REPORT_PATH = "/pb/openapi/newad/abaReport"
API_VERSION = "2"
ORIGIN_SYSTEM = "amazon_brand_analytics_search_terms"
PROVIDER_ADAPTER = "lingxing_erp_openapi"
APP_ID_ENV = "LINGXING_APP_ID"
APP_SECRET_ENV = "LINGXING_APP_SECRET"
ACCESS_TOKEN_FIELD = "access_" "token"

DEFAULT_JSON_RESPONSE_LIMIT = 2 * 1024 * 1024
DEFAULT_DOWNLOAD_LIMIT = 1024 * 1024 * 1024
DEFAULT_EXTRACTED_LIMIT = 8 * 1024 * 1024 * 1024
LEGACY_IN_MEMORY_LIMIT = 128 * 1024 * 1024
HARD_DOWNLOAD_LIMIT = DEFAULT_DOWNLOAD_LIMIT
HARD_EXTRACTED_LIMIT = DEFAULT_EXTRACTED_LIMIT
DOWNLOAD_CHUNK_SIZE = 1024 * 1024
GZIP_PREFIX_LIMIT = 2 * 1024 * 1024
MAX_ZIP_ENTRIES = 100
MAX_XLSX_ENTRIES = 100
MAX_COMPRESSION_RATIO = 200
TOKEN_SUCCESS_CODE_VARIANTS: tuple[tuple[type, Any], ...] = (
    (int, 200),
    (str, "200"),
)
ABA_SUCCESS_CODE_VARIANTS: tuple[tuple[type, Any], ...] = ((int, 0),)


class AdapterError(RuntimeError):
    """Stable failure with a machine-readable code and secret-safe message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, repr=False)
class LingxingCredentials:
    app_id: str
    secret_value: str

    @classmethod
    def from_env(
        cls, environ: Mapping[str, str] | None = None
    ) -> "LingxingCredentials":
        source = os.environ if environ is None else environ
        app_id = source.get(APP_ID_ENV, "")
        secret_value = source.get(APP_SECRET_ENV, "")
        if not app_id or not secret_value:
            missing = [
                name
                for name, value in (
                    (APP_ID_ENV, app_id),
                    (APP_SECRET_ENV, secret_value),
                )
                if not value
            ]
            raise AdapterError(
                "MISSING_CREDENTIALS",
                "missing required environment variable(s): " + ", ".join(missing),
            )
        if "\x00" in app_id or "\x00" in secret_value:
            raise AdapterError(
                "INVALID_CREDENTIALS", "credential values must not contain NUL bytes"
            )
        return cls(app_id=app_id, secret_value=secret_value)


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes
    final_url: str


@dataclass(frozen=True)
class StreamedDownload:
    path: Path
    sha256: str
    byte_size: int
    headers: Mapping[str, str]
    final_url: str


@dataclass(frozen=True)
class LogicalGzipReport:
    sha256: str
    byte_size: int
    report_specification: Mapping[str, Any]
    period_start: str
    period_end: str
    iso_week_key: str


class HttpTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
        max_response_bytes: int,
    ) -> HttpResponse:
        """Perform one HTTP request and return a size-bounded response."""


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection that dials only addresses from one validated lookup."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        resolved_addresses: Sequence[tuple[int, int, int, tuple[Any, ...]]],
        context: ssl.SSLContext,
        timeout: float,
    ) -> None:
        super().__init__(host=host, port=port, timeout=timeout, context=context)
        self._resolved_addresses = tuple(resolved_addresses)

    def connect(self) -> None:
        last_error: OSError | None = None
        for family, socktype, proto, sockaddr in self._resolved_addresses:
            raw_socket: socket.socket | None = None
            try:
                raw_socket = socket.socket(family, socktype, proto)
                raw_socket.settimeout(self.timeout)
                raw_socket.connect(sockaddr)
                self.sock = self._context.wrap_socket(
                    raw_socket,
                    server_hostname=self.host.rstrip("."),
                )
                return
            except OSError as exc:
                last_error = exc
                if raw_socket is not None:
                    raw_socket.close()
        if last_error is None:
            raise OSError("no validated HTTPS address is available")
        raise OSError("all validated HTTPS addresses failed") from last_error


class UrllibTransport:
    """Small DNS-pinned HTTPS transport with redirects disabled."""

    def __init__(
        self,
        *,
        ssl_context: ssl.SSLContext | None = None,
        resolver: Callable[..., Sequence[Any]] = socket.getaddrinfo,
        connection_factory: Callable[..., Any] = _PinnedHTTPSConnection,
    ) -> None:
        effective_context = (
            ssl.create_default_context() if ssl_context is None else ssl_context
        )
        if (
            effective_context.check_hostname is not True
            or effective_context.verify_mode != ssl.CERT_REQUIRED
        ):
            raise AdapterError(
                "UNSAFE_TLS_CONTEXT",
                "TLS context must require certificate and hostname verification",
            )
        self._ssl_context = effective_context
        self._resolver = resolver
        self._connection_factory = connection_factory

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
        max_response_bytes: int,
    ) -> HttpResponse:
        parsed = _require_https(url, code="INSECURE_REQUEST_URL")
        resolved_addresses = _require_public_download_target(
            parsed,
            resolver=self._resolver,
        )
        if max_response_bytes <= 0:
            raise AdapterError(
                "INVALID_SIZE_LIMIT", "max_response_bytes must be positive"
            )
        host = str(parsed.hostname)
        port = parsed.port or 443
        target = urllib.parse.urlunsplit(
            ("", "", parsed.path or "/", parsed.query, "")
        )
        connection = self._connection_factory(
            host,
            port,
            resolved_addresses=resolved_addresses,
            context=self._ssl_context,
            timeout=timeout,
        )
        try:
            connection.request(
                method.upper(),
                target,
                body=body,
                headers=dict(headers),
            )
            response = connection.getresponse()
            if 300 <= int(response.status):
                raise AdapterError(
                    "HTTP_ERROR",
                    f"remote service returned HTTP {int(response.status)}",
                )
            content_length = response.headers.get("Content-Length")
            if content_length:
                try:
                    declared_size = int(content_length)
                except ValueError:
                    raise AdapterError(
                        "INVALID_CONTENT_LENGTH",
                        "server returned a non-integer Content-Length",
                    ) from None
                if declared_size > max_response_bytes:
                    raise AdapterError(
                        "RESPONSE_TOO_LARGE",
                        f"response exceeds {max_response_bytes} bytes",
                    )
            payload = response.read(max_response_bytes + 1)
            if len(payload) > max_response_bytes:
                raise AdapterError(
                    "RESPONSE_TOO_LARGE",
                    f"response exceeds {max_response_bytes} bytes",
                )
            return HttpResponse(
                status=int(response.status),
                headers={key: value for key, value in response.headers.items()},
                body=payload,
                final_url=url,
            )
        except AdapterError:
            raise
        except (TimeoutError, OSError, http.client.HTTPException) as exc:
            raise AdapterError(
                "NETWORK_ERROR", f"HTTPS request failed: {type(exc).__name__}"
            ) from None
        finally:
            connection.close()

    def download_to_file(
        self,
        url: str,
        *,
        destination: Path,
        headers: Mapping[str, str],
        timeout: float,
        max_response_bytes: int,
    ) -> StreamedDownload:
        """Stream one HTTPS response to a new file without buffering it in RAM."""

        parsed = _require_https(url, code="INSECURE_REQUEST_URL")
        resolved_addresses = _require_public_download_target(
            parsed,
            resolver=self._resolver,
        )
        if max_response_bytes <= 0:
            raise AdapterError(
                "INVALID_SIZE_LIMIT", "max_response_bytes must be positive"
            )
        if destination.exists() or destination.is_symlink():
            raise AdapterError(
                "OUTPUT_CONFLICT", "stream destination must be a new regular file"
            )
        host = str(parsed.hostname)
        port = parsed.port or 443
        target = urllib.parse.urlunsplit(
            ("", "", parsed.path or "/", parsed.query, "")
        )
        connection = self._connection_factory(
            host,
            port,
            resolved_addresses=resolved_addresses,
            context=self._ssl_context,
            timeout=timeout,
        )
        try:
            connection.request(
                "GET",
                target,
                body=None,
                headers=dict(headers),
            )
            response = connection.getresponse()
            status = int(response.status)
            if status < 200 or status >= 300:
                raise AdapterError(
                    "HTTP_ERROR",
                    f"remote service returned HTTP {status}",
                )
            content_length = response.headers.get("Content-Length")
            declared_size: int | None = None
            if content_length:
                try:
                    declared_size = int(content_length)
                except ValueError:
                    raise AdapterError(
                        "INVALID_CONTENT_LENGTH",
                        "server returned a non-integer Content-Length",
                    ) from None
                if declared_size < 0:
                    raise AdapterError(
                        "INVALID_CONTENT_LENGTH",
                        "server returned a negative Content-Length",
                    )
                if declared_size > max_response_bytes:
                    raise AdapterError(
                        "RESPONSE_TOO_LARGE",
                        f"response exceeds {max_response_bytes} bytes",
                    )
            content_encoding = str(
                response.headers.get("Content-Encoding") or ""
            ).strip()
            if content_encoding and content_encoding.lower() != "identity":
                raise AdapterError(
                    "UNEXPECTED_CONTENT_ENCODING",
                    "download response must use identity transfer encoding",
                )
            digest = hashlib.sha256()
            byte_size = 0
            try:
                with destination.open("xb") as handle:
                    os.chmod(destination, 0o600)
                    while True:
                        chunk = response.read(DOWNLOAD_CHUNK_SIZE)
                        if not chunk:
                            break
                        byte_size += len(chunk)
                        if byte_size > max_response_bytes:
                            raise AdapterError(
                                "RESPONSE_TOO_LARGE",
                                f"response exceeds {max_response_bytes} bytes",
                            )
                        handle.write(chunk)
                        digest.update(chunk)
                    handle.flush()
                    os.fsync(handle.fileno())
            except Exception:
                destination.unlink(missing_ok=True)
                raise
            if declared_size is not None and byte_size != declared_size:
                destination.unlink(missing_ok=True)
                raise AdapterError(
                    "TRUNCATED_DOWNLOAD",
                    "downloaded byte count does not match Content-Length",
                )
            return StreamedDownload(
                path=destination,
                sha256=digest.hexdigest(),
                byte_size=byte_size,
                headers={
                    key: value for key, value in response.headers.items()
                },
                final_url=url,
            )
        except AdapterError:
            destination.unlink(missing_ok=True)
            raise
        except (TimeoutError, OSError, http.client.HTTPException) as exc:
            destination.unlink(missing_ok=True)
            raise AdapterError(
                "NETWORK_ERROR", f"HTTPS download failed: {type(exc).__name__}"
            ) from None
        finally:
            connection.close()


@dataclass(frozen=True)
class DownloadArtifacts:
    zip_path: Path
    report_path: Path
    metadata_path: Path
    zip_sha256: str
    report_sha256: str
    metadata: Mapping[str, Any]


def _require_https(url: str, *, code: str) -> urllib.parse.SplitResult:
    try:
        parsed = urllib.parse.urlsplit(url)
        # Accessing the port also validates malformed bracket/port forms.
        parsed.port
    except ValueError:
        raise AdapterError(code, "URL is malformed") from None
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise AdapterError(code, "only absolute HTTPS URLs are allowed")
    if parsed.port not in (None, 443):
        raise AdapterError(code, "only HTTPS port 443 is allowed")
    if parsed.username is not None or parsed.password is not None:
        raise AdapterError(code, "URLs containing userinfo are not allowed")
    _reject_obvious_private_hostname(parsed.hostname, code=code)
    return parsed


def _reject_obvious_private_hostname(hostname: str, *, code: str) -> None:
    normalized = hostname.rstrip(".").lower()
    if normalized == "localhost" or normalized.endswith(".localhost"):
        raise AdapterError(code, "download host must be publicly routable")
    try:
        address = ipaddress.ip_address(normalized.split("%", 1)[0])
    except ValueError:
        return
    if not address.is_global:
        raise AdapterError(code, "download host must be publicly routable")


def _doh_lookup_a_records(
    hostname: str,
    *,
    timeout: float = TRUSTED_DOH_TIMEOUT_SECONDS,
) -> tuple[str, ...]:
    """Resolve ``hostname`` to IPv4 literals through a trusted DoH endpoint.

    The endpoints are dialled by IP literal so this path needs no system DNS at
    all, which is the point: it is used when the local resolver is a proxy
    fake-IP resolver and therefore cannot report the real public address. TLS
    certificate and hostname verification stay enabled for the DoH call itself,
    and every returned literal is still validated as globally routable by the
    caller before it is pinned.
    """

    context = ssl.create_default_context()
    if context.check_hostname is not True or context.verify_mode != ssl.CERT_REQUIRED:
        raise AdapterError(
            "UNSAFE_TLS_CONTEXT",
            "TLS context must require certificate and hostname verification",
        )
    query = urllib.parse.urlencode({"name": hostname, "type": "A"})
    last_error: Exception | None = None
    for endpoint_ip, endpoint_path in TRUSTED_DOH_ENDPOINTS:
        connection: http.client.HTTPSConnection | None = None
        try:
            connection = http.client.HTTPSConnection(
                endpoint_ip,
                443,
                timeout=timeout,
                context=context,
            )
            connection.request(
                "GET",
                f"{endpoint_path}?{query}",
                headers={"accept": "application/dns-json"},
            )
            response = connection.getresponse()
            if int(response.status) != 200:
                raise AdapterError(
                    "TRUSTED_DNS_FAILED",
                    f"trusted resolver returned HTTP {int(response.status)}",
                )
            payload = response.read(TRUSTED_DOH_MAX_RESPONSE_BYTES + 1)
            if len(payload) > TRUSTED_DOH_MAX_RESPONSE_BYTES:
                raise AdapterError(
                    "TRUSTED_DNS_FAILED", "trusted resolver response is too large"
                )
            document = json.loads(payload.decode("utf-8"))
        except AdapterError as exc:
            last_error = exc
            continue
        except (OSError, ValueError, http.client.HTTPException) as exc:
            last_error = exc
            continue
        finally:
            if connection is not None:
                connection.close()
        if not isinstance(document, Mapping):
            continue
        answers = document.get("Answer")
        if not isinstance(answers, Sequence) or isinstance(answers, (str, bytes)):
            continue
        literals: list[str] = []
        for answer in answers:
            if not isinstance(answer, Mapping) or answer.get("type") != 1:
                continue
            value = answer.get("data")
            if not isinstance(value, str):
                continue
            try:
                ipaddress.IPv4Address(value)
            except ValueError:
                continue
            if value not in literals:
                literals.append(value)
        if literals:
            return tuple(literals)
    if last_error is not None:
        raise AdapterError(
            "TRUSTED_DNS_FAILED",
            f"trusted resolver lookup failed: {type(last_error).__name__}",
        )
    raise AdapterError(
        "TRUSTED_DNS_FAILED", "trusted resolver returned no usable A records"
    )


def _trusted_resolver(
    hostname: str,
    port: int,
    *,
    type: int = socket.SOCK_STREAM,
) -> list[tuple[int, int, int, str, tuple[Any, ...]]]:
    """``getaddrinfo``-shaped adapter over :func:`_doh_lookup_a_records`."""

    del type
    return [
        (
            socket.AF_INET,
            socket.SOCK_STREAM,
            socket.IPPROTO_TCP,
            "",
            (literal, port),
        )
        for literal in _doh_lookup_a_records(hostname)
    ]


def _addresses_are_all_non_global(addresses: Sequence[Any]) -> bool:
    """Report whether every resolved address is outside public address space."""

    saw_address = False
    for item in addresses:
        try:
            raw_address = str(item[4][0]).split("%", 1)[0]
            address = ipaddress.ip_address(raw_address)
        except (IndexError, TypeError, ValueError):
            return False
        saw_address = True
        if address.is_global:
            return False
    return saw_address


def _require_public_download_target(
    parsed: urllib.parse.SplitResult,
    *,
    resolver: Callable[..., Sequence[Any]] = socket.getaddrinfo,
    trusted_resolver: Callable[..., Sequence[Any]] | None = _trusted_resolver,
) -> tuple[tuple[int, int, int, tuple[Any, ...]], ...]:
    """Reject DNS targets that currently resolve outside public address space.

    LingXing may return different public CDN hosts, so this cannot use a static
    hostname allowlist. The authenticated provider response remains a trust
    boundary; this check blocks localhost, literals, and ordinary private,
    loopback, link-local, multicast, or reserved DNS resolutions.

    When the system resolver answers with only non-global addresses the lookup
    is retried once through ``trusted_resolver``. A local proxy running in
    fake-IP mode answers every name with a placeholder from a reserved range,
    which is indistinguishable here from a genuinely unsafe target; consulting a
    trusted out-of-band resolver recovers the real address instead of relaxing
    the check. The retried answer is validated exactly like the first one, so
    the connection is still pinned to a verified public IP.
    """

    hostname = parsed.hostname
    if not hostname:
        raise AdapterError(
            "UNSAFE_DOWNLOAD_HOST", "download host must be publicly routable"
        )
    _reject_obvious_private_hostname(hostname, code="UNSAFE_DOWNLOAD_HOST")
    try:
        addresses = resolver(
            hostname,
            parsed.port or 443,
            type=socket.SOCK_STREAM,
        )
    except (OSError, ValueError):
        raise AdapterError(
            "DOWNLOAD_DNS_FAILED", "download host could not be resolved safely"
        ) from None
    if trusted_resolver is not None and _addresses_are_all_non_global(addresses):
        addresses = trusted_resolver(
            hostname,
            parsed.port or 443,
            type=socket.SOCK_STREAM,
        )
    resolved: set[str] = set()
    validated: list[tuple[int, int, int, tuple[Any, ...]]] = []
    port = parsed.port or 443
    for item in addresses:
        try:
            family = int(item[0])
            proto = int(item[2])
            raw_address = str(item[4][0]).split("%", 1)[0]
            address = ipaddress.ip_address(raw_address)
        except (IndexError, TypeError, ValueError):
            raise AdapterError(
                "UNSAFE_DOWNLOAD_HOST",
                "download host returned an invalid address",
            ) from None
        if not address.is_global:
            raise AdapterError(
                "UNSAFE_DOWNLOAD_HOST",
                "download host must resolve only to public addresses",
            )
        if family == socket.AF_INET:
            sockaddr: tuple[Any, ...] = (str(address), port)
        elif family == socket.AF_INET6:
            original = item[4]
            flowinfo = int(original[2]) if len(original) > 2 else 0
            scope_id = int(original[3]) if len(original) > 3 else 0
            sockaddr = (str(address), port, flowinfo, scope_id)
        else:
            raise AdapterError(
                "UNSAFE_DOWNLOAD_HOST",
                "download host returned an unsupported address family",
            )
        normalized_address = str(address)
        if normalized_address in resolved:
            continue
        resolved.add(normalized_address)
        validated.append(
            (
                family,
                socket.SOCK_STREAM,
                proto or socket.IPPROTO_TCP,
                sockaddr,
            )
        )
    if not resolved:
        raise AdapterError(
            "DOWNLOAD_DNS_FAILED", "download host returned no usable addresses"
        )
    return tuple(validated)


def _serialize_signing_value(value: Any) -> str:
    if isinstance(value, (dict, list)) or value is None or isinstance(value, bool):
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    if isinstance(value, (str, int, float)):
        return str(value)
    raise AdapterError(
        "UNSUPPORTED_SIGNING_VALUE",
        f"unsupported signing value type: {type(value).__name__}",
    )


def canonical_signing_text(parameters: Mapping[str, Any]) -> str:
    """Return LingXing's ASCII-key-sorted ``key=value&...`` signing text.

    Empty strings are omitted.  ``null`` participates as the JSON token
    ``null``; dictionaries and lists use compact, key-sorted JSON.
    """

    keys: list[str] = []
    for key in parameters:
        if not isinstance(key, str) or not key:
            raise AdapterError(
                "INVALID_SIGNING_KEY", "signing keys must be non-empty strings"
            )
        try:
            key.encode("ascii")
        except UnicodeEncodeError as exc:
            raise AdapterError(
                "INVALID_SIGNING_KEY", "signing keys must contain ASCII only"
            ) from exc
        keys.append(key)
    pairs: list[str] = []
    for key in sorted(keys, key=lambda item: item.encode("ascii")):
        value = parameters[key]
        if value == "":
            continue
        pairs.append(f"{key}={_serialize_signing_value(value)}")
    return "&".join(pairs)


def _aes_ecb_pkcs7_encrypt(plaintext: bytes, key: bytes) -> bytes:
    if len(key) not in {16, 24, 32}:
        raise AdapterError(
            "INVALID_APP_ID_AES_KEY",
            "LINGXING_APP_ID must encode to 16, 24, or 32 UTF-8 bytes",
        )
    try:
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise AdapterError(
            "MISSING_CRYPTOGRAPHY",
            "the cryptography package is required for LingXing request signing",
        ) from exc
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def build_signature(
    parameters: Mapping[str, Any],
    app_id: str,
    *,
    encrypt: Callable[[bytes, bytes], bytes] = _aes_ecb_pkcs7_encrypt,
) -> str:
    """MD5-uppercase, AES/ECB/PKCS7 encrypt, then Base64 encode."""

    canonical = canonical_signing_text(parameters)
    md5_upper = hashlib.md5(canonical.encode("utf-8")).hexdigest().upper()
    encrypted = encrypt(md5_upper.encode("ascii"), app_id.encode("utf-8"))
    return base64.b64encode(encrypted).decode("ascii")


def _multipart_form(fields: Mapping[str, str]) -> tuple[bytes, str]:
    boundary = "----lingxing-aba-" + secrets.token_hex(16)
    chunks: list[bytes] = []
    for name, value in fields.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
            raise AdapterError("INVALID_FORM_FIELD", "invalid multipart field name")
        chunks.extend(
            [
                f"--{boundary}\r\n".encode("ascii"),
                (
                    f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                ).encode("ascii"),
                value.encode("utf-8"),
                b"\r\n",
            ]
        )
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _decode_json_response(
    response: HttpResponse,
    *,
    operation: str,
    accepted_application_codes: Sequence[tuple[type, Any]],
) -> Mapping[str, Any]:
    if response.status < 200 or response.status >= 300:
        raise AdapterError(
            "REMOTE_REJECTED",
            f"{operation} returned HTTP {response.status}",
        )
    try:
        value = json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise AdapterError(
            "INVALID_JSON_RESPONSE", f"{operation} did not return valid UTF-8 JSON"
        ) from None
    if not isinstance(value, dict):
        raise AdapterError(
            "INVALID_JSON_RESPONSE", f"{operation} response must be an object"
        )
    # LingXing's live token response serializes code as the exact string "200"
    # even though its field table labels it as an integer. Match explicit JSON
    # types and literals so booleans, floats, padded strings, signed strings and
    # other coercible values cannot pass. Do not surface a remote message or
    # response body because an upstream diagnostic can echo request material.
    application_code = value.get("code")
    if not any(
        type(application_code) is expected_type
        and application_code == expected_literal
        for expected_type, expected_literal in accepted_application_codes
    ):
        raise AdapterError(
            "REMOTE_APPLICATION_ERROR",
            f"{operation} returned a non-success application code",
        )
    return value


def _response_data(payload: Mapping[str, Any], *, operation: str) -> Mapping[str, Any]:
    data = payload.get("data")
    if not isinstance(data, dict):
        raise AdapterError(
            "MISSING_RESPONSE_DATA", f"{operation} response has no data object"
        )
    return data


def request_access_token(
    credentials: LingxingCredentials,
    *,
    transport: HttpTransport,
    timeout: float,
) -> str:
    body, content_type = _multipart_form(
        {"appId": credentials.app_id, "appSecret": credentials.secret_value}
    )
    response = transport.request(
        "POST",
        API_HOST + TOKEN_PATH,
        headers={
            "Accept": "application/json",
            "Content-Type": content_type,
            "User-Agent": "big-product-accessory-operator/lingxing-aba",
        },
        body=body,
        timeout=timeout,
        max_response_bytes=DEFAULT_JSON_RESPONSE_LIMIT,
    )
    _require_expected_api_host(response.final_url)
    payload = _decode_json_response(
        response,
        operation="access-token request",
        accepted_application_codes=TOKEN_SUCCESS_CODE_VARIANTS,
    )
    data = _response_data(payload, operation="access-token request")
    token = data.get(ACCESS_TOKEN_FIELD)
    if (
        not isinstance(token, str)
        or not token
        or token != token.strip()
    ):
        raise AdapterError(
            "MISSING_ACCESS_TOKEN",
            "access-token response does not contain data.access_token",
        )
    return token


def _require_expected_api_host(url: str) -> None:
    parsed = _require_https(url, code="UNEXPECTED_API_URL")
    if parsed.hostname.lower() != "openapi.lingxing.com":
        raise AdapterError(
            "UNEXPECTED_API_HOST", "API response came from an unexpected host"
        )


def request_aba_report(
    credentials: LingxingCredentials,
    token_value: str,
    *,
    country: str,
    data_start_time: str,
    transport: HttpTransport,
    timeout: float,
    timestamp: int | None = None,
) -> Mapping[str, Any]:
    if (
        not isinstance(token_value, str)
        or not token_value
        or token_value != token_value.strip()
    ):
        raise AdapterError("MISSING_ACCESS_TOKEN", "access token must not be empty")
    body_parameters = {
        "country": _normalize_country(country),
        "data_start_time": _normalize_weekly_report_date(data_start_time),
    }
    public_parameters: dict[str, Any] = {
        ACCESS_TOKEN_FIELD: token_value,
        "app_key": credentials.app_id,
        "timestamp": int(time.time()) if timestamp is None else int(timestamp),
    }
    signature = build_signature({**body_parameters, **public_parameters}, credentials.app_id)
    query = urllib.parse.urlencode({**public_parameters, "sign": signature})
    body = json.dumps(
        body_parameters,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    response = transport.request(
        "POST",
        f"{API_HOST}{ABA_REPORT_PATH}?{query}",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json; charset=utf-8",
            "X-API-VERSION": API_VERSION,
            "User-Agent": "big-product-accessory-operator/lingxing-aba",
        },
        body=body,
        timeout=timeout,
        max_response_bytes=DEFAULT_JSON_RESPONSE_LIMIT,
    )
    _require_expected_api_host(response.final_url)
    payload = _decode_json_response(
        response,
        operation="ABA report request",
        accepted_application_codes=ABA_SUCCESS_CODE_VARIANTS,
    )
    data = dict(_response_data(payload, operation="ABA report request"))
    download_url = data.get("url")
    if not isinstance(download_url, str) or not download_url:
        raise AdapterError(
            "MISSING_REPORT_URL", "ABA report response has no data.url"
        )
    _require_https(download_url, code="INSECURE_DOWNLOAD_URL")
    report_period = data.get("report_period")
    if not isinstance(report_period, str) or report_period != "WEEK":
        raise AdapterError(
            "UNEXPECTED_REPORT_PERIOD", "ABA report period must be WEEK"
        )
    response_country = data.get("country")
    if (
        not isinstance(response_country, str)
        or response_country != body_parameters["country"]
    ):
        raise AdapterError(
            "REPORT_COUNTRY_MISMATCH",
            "ABA report country does not match the request",
        )
    response_start = data.get("data_start_time")
    if not isinstance(response_start, str) or (
        response_start != body_parameters["data_start_time"]
    ):
        raise AdapterError(
            "REPORT_PERIOD_MISMATCH",
            "ABA report start date does not match the request",
        )
    return data


def download_report_zip(
    url: str,
    *,
    transport: HttpTransport,
    timeout: float,
    max_download_bytes: int,
) -> bytes:
    if max_download_bytes > HARD_DOWNLOAD_LIMIT:
        raise AdapterError(
            "SIZE_LIMIT_TOO_HIGH",
            f"download limit may not exceed {HARD_DOWNLOAD_LIMIT} bytes",
        )
    _require_https(url, code="INSECURE_DOWNLOAD_URL")
    response = transport.request(
        "GET",
        url,
        headers={
            "Accept": "application/zip, application/octet-stream",
            "Accept-Encoding": "identity",
            "User-Agent": "big-product-accessory-operator/lingxing-aba",
        },
        body=None,
        timeout=timeout,
        max_response_bytes=max_download_bytes,
    )
    _require_https(response.final_url, code="INSECURE_DOWNLOAD_URL")
    if response.status < 200 or response.status >= 300:
        raise AdapterError(
            "DOWNLOAD_REJECTED",
            f"report download returned HTTP {response.status}",
        )
    if len(response.body) > max_download_bytes:
        raise AdapterError(
            "DOWNLOAD_TOO_LARGE",
            f"report archive exceeds {max_download_bytes} bytes",
        )
    return response.body


def _safe_report_member(
    payload: bytes, *, max_extracted_bytes: int
) -> tuple[str, bytes]:
    if max_extracted_bytes > LEGACY_IN_MEMORY_LIMIT:
        raise AdapterError(
            "SIZE_LIMIT_TOO_HIGH",
            "legacy tabular extraction may not exceed "
            f"{LEGACY_IN_MEMORY_LIMIT} bytes",
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except (OSError, zipfile.BadZipFile) as exc:
        raise AdapterError("INVALID_ZIP", "download is not a valid ZIP archive") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise AdapterError("ZIP_TOO_MANY_ENTRIES", "ZIP contains too many entries")
        files = [info for info in infos if not info.is_dir()]
        if len(files) != 1:
            raise AdapterError(
                "ZIP_FILE_COUNT",
                "ZIP must contain exactly one non-directory CSV or XLSX file",
            )
        info = files[0]
        normalized = info.filename.replace("\\", "/")
        member_path = PurePosixPath(normalized)
        mode = (info.external_attr >> 16) & 0o170000
        if (
            not normalized
            or "\x00" in normalized
            or member_path.is_absolute()
            or ".." in member_path.parts
            or re.match(r"^[A-Za-z]:", normalized)
            or mode == 0o120000
        ):
            raise AdapterError("ZIP_SLIP", "unsafe ZIP member path or file type")
        suffix = member_path.suffix.lower()
        if suffix not in {".csv", ".xlsx"}:
            raise AdapterError(
                "UNSUPPORTED_REPORT_FILE",
                "ZIP member must be a CSV or XLSX file",
            )
        if info.file_size > max_extracted_bytes:
            raise AdapterError(
                "EXTRACTED_FILE_TOO_LARGE",
                f"report exceeds {max_extracted_bytes} extracted bytes",
            )
        if (
            info.compress_size > 0
            and info.file_size > info.compress_size * MAX_COMPRESSION_RATIO
        ):
            raise AdapterError(
                "SUSPICIOUS_COMPRESSION_RATIO",
                "ZIP member compression ratio exceeds the safety limit",
            )
        try:
            with archive.open(info, "r") as handle:
                report = handle.read(max_extracted_bytes + 1)
        except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
            raise AdapterError("ZIP_READ_FAILED", "cannot safely read ZIP member") from exc
        if len(report) > max_extracted_bytes:
            raise AdapterError(
                "EXTRACTED_FILE_TOO_LARGE",
                f"report exceeds {max_extracted_bytes} extracted bytes",
            )
        _validate_extracted_report(member_path.name, report)
        return member_path.name, report


def _validate_extracted_report(member_name: str, payload: bytes) -> None:
    suffix = Path(member_name).suffix.lower()
    if suffix == ".csv":
        encoding = (
            "utf-16"
            if payload.startswith((b"\xff\xfe", b"\xfe\xff"))
            else "utf-8-sig"
        )
        try:
            text = payload.decode(encoding)
            first_row = next(csv.reader(io.StringIO(text)), None)
        except (UnicodeError, csv.Error):
            raise AdapterError(
                "INVALID_REPORT_CONTENT",
                "CSV report is not structurally readable",
            ) from None
        if first_row is None or not any(cell.strip() for cell in first_row):
            raise AdapterError(
                "INVALID_REPORT_CONTENT", "CSV report has no readable first row"
            )
        return
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as workbook:
            required = {"[Content_Types].xml", "xl/workbook.xml"}
            found: set[str] = set()
            for index, info in enumerate(workbook.infolist(), start=1):
                if index > MAX_XLSX_ENTRIES:
                    raise AdapterError(
                        "XLSX_TOO_MANY_ENTRIES",
                        "XLSX package contains too many members",
                    )
                if info.filename in required:
                    found.add(info.filename)
    except AdapterError:
        raise
    except (OSError, zipfile.BadZipFile):
        raise AdapterError(
            "INVALID_REPORT_CONTENT", "XLSX report is not a valid ZIP package"
        ) from None
    if found != required:
        raise AdapterError(
            "INVALID_REPORT_CONTENT",
            "XLSX report is missing required workbook members",
        )


def _write_immutable(path: Path, payload: bytes) -> None:
    _secure_directory(path.parent)
    expected_sha256 = hashlib.sha256(payload).hexdigest()

    def verify_existing() -> None:
        if path.is_symlink() or not path.is_file():
            raise AdapterError(
                "OUTPUT_CONFLICT",
                f"refusing to use non-regular artifact {path.name}",
            )
        try:
            if (
                path.stat().st_size != len(payload)
                or _file_sha256(path) != expected_sha256
            ):
                raise AdapterError(
                    "OUTPUT_CONFLICT",
                    f"refusing to overwrite non-identical artifact {path.name}",
                )
            os.chmod(path, 0o600)
        except AdapterError:
            raise
        except OSError as exc:
            raise AdapterError(
                "OUTPUT_UNREADABLE", f"cannot verify existing artifact {path.name}"
            ) from exc

    if path.exists() or path.is_symlink():
        verify_existing()
        return
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        with temporary.open("xb") as handle:
            os.chmod(temporary, 0o600)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            verify_existing()
        else:
            os.chmod(path, 0o600)
    except OSError as exc:
        raise AdapterError(
            "OUTPUT_WRITE_FAILED", f"cannot write artifact {path.name}"
        ) from exc
    finally:
        temporary.unlink(missing_ok=True)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(DOWNLOAD_CHUNK_SIZE), b""):
                digest.update(chunk)
    except OSError as exc:
        raise AdapterError(
            "OUTPUT_UNREADABLE", f"cannot hash artifact {path.name}"
        ) from exc
    return digest.hexdigest()


def _secure_directory(path: Path) -> Path:
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_symlink() or not path.is_dir():
            raise AdapterError(
                "OUTPUT_CONFLICT", f"artifact directory {path.name} is unsafe"
            )
        os.chmod(path, 0o700)
    except AdapterError:
        raise
    except OSError as exc:
        raise AdapterError(
            "OUTPUT_WRITE_FAILED", f"cannot secure artifact directory {path.name}"
        ) from exc
    return path


def _adopt_immutable_file(
    temporary: Path,
    target: Path,
    *,
    expected_sha256: str,
    expected_size: int,
) -> None:
    _secure_directory(target.parent)
    if target.is_symlink():
        temporary.unlink(missing_ok=True)
        raise AdapterError(
            "OUTPUT_CONFLICT", f"refusing to use symlink artifact {target.name}"
        )
    def verify_existing() -> None:
        if (
            target.is_symlink()
            or not target.is_file()
            or target.stat().st_size != expected_size
            or _file_sha256(target) != expected_sha256
        ):
            temporary.unlink(missing_ok=True)
            raise AdapterError(
                "OUTPUT_CONFLICT",
                f"existing artifact {target.name} does not match its content identity",
            )
        temporary.unlink(missing_ok=True)
        try:
            os.chmod(target, 0o600)
        except OSError as exc:
            raise AdapterError(
                "OUTPUT_WRITE_FAILED",
                f"cannot secure existing artifact {target.name}",
            ) from exc
    if target.exists():
        verify_existing()
        return
    try:
        os.link(temporary, target)
        temporary.unlink()
        os.chmod(target, 0o600)
    except FileExistsError:
        verify_existing()
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise AdapterError(
            "OUTPUT_WRITE_FAILED", f"cannot retain artifact {target.name}"
        ) from exc


def _redacted_url(url: str) -> Mapping[str, str]:
    parsed = _require_https(url, code="INSECURE_DOWNLOAD_URL")
    return {
        "scheme": "https",
        "host": parsed.hostname.lower(),
        "path": "/" if (parsed.path or "/") == "/" else "[REDACTED]",
        "path_sha256": hashlib.sha256((parsed.path or "/").encode("utf-8")).hexdigest(),
        "query": "[REDACTED]" if parsed.query else "",
    }


def _provider_period_bounds(data_start_time: str) -> tuple[str, str]:
    normalized_start = _normalize_weekly_report_date(data_start_time)
    period_start = date.fromisoformat(normalized_start)
    period_end = period_start + timedelta(days=6)
    return period_start.isoformat(), period_end.isoformat()


def _validate_report_response_metadata(
    *,
    country: str,
    data_start_time: str,
    report_response: Mapping[str, Any],
) -> str:
    normalized_country = _normalize_country(country)
    normalized_start = _normalize_weekly_report_date(data_start_time)
    if report_response.get("country") != normalized_country:
        raise AdapterError(
            "REPORT_COUNTRY_MISMATCH",
            "ABA report country does not match the request",
        )
    if report_response.get("data_start_time") != normalized_start:
        raise AdapterError(
            "REPORT_PERIOD_MISMATCH",
            "ABA report start date does not match the request",
        )
    if report_response.get("report_period") != "WEEK":
        raise AdapterError(
            "UNEXPECTED_REPORT_PERIOD", "ABA report period must be WEEK"
        )
    download_url = report_response.get("url")
    if not isinstance(download_url, str) or not download_url:
        raise AdapterError("MISSING_REPORT_URL", "report response has no URL")
    _require_https(download_url, code="INSECURE_DOWNLOAD_URL")
    return download_url


def _metadata_document(
    *,
    country: str,
    data_start_time: str,
    report_response: Mapping[str, Any],
    retrieved_at: str,
    archive_path: Path,
    archive_sha256: str,
    archive_size: int,
    report_path: Path,
    report_sha256: str,
    report_size: int,
    source_member_name: str,
    media_type: str,
    representation: str,
    provider_report_specification: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    normalized_country = _normalize_country(country)
    period_start, period_end = _provider_period_bounds(data_start_time)
    download_url = _validate_report_response_metadata(
        country=normalized_country,
        data_start_time=period_start,
        report_response=report_response,
    )
    metadata: dict[str, Any] = {
        "schema_version": "1.1.0",
        "origin_system": ORIGIN_SYSTEM,
        "provider_adapter": PROVIDER_ADAPTER,
        "source_kind": "AMAZON_ABA_EXPORT",
        "retrieved_at": retrieved_at,
        "request": {
            "country": normalized_country,
            "data_start_time": period_start,
            "report_period": "WEEK",
            "period_start": period_start,
            "period_end": period_end,
            "period_calendar": "AMAZON_SUNDAY_SATURDAY",
        },
        "provider_response": {
            "country": report_response.get("country"),
            "data_start_time": report_response.get("data_start_time"),
            "report_period": report_response.get("report_period"),
            "download_url": _redacted_url(download_url),
        },
        "archive": {
            "path": str(archive_path),
            "sha256": archive_sha256,
            "byte_size": archive_size,
        },
        "extracted_report": {
            "path": str(report_path),
            "source_member_name": source_member_name,
            "sha256": report_sha256,
            "byte_size": report_size,
            "media_type": media_type,
            "representation": representation,
        },
        "credential_handling": {
            "source": "environment",
            "variable_names": [APP_ID_ENV, APP_SECRET_ENV],
            "credentials_persisted": False,
            "access_token_persisted": False,
        },
        "canonical_observation_identity": (
            "amazon_aba:{marketplace}:{period_end}:{normalized_keyword}"
        ),
    }
    if provider_report_specification is not None:
        metadata["provider_report_specification"] = dict(
            provider_report_specification
        )
    return metadata


def _parse_report_specification(prefix: bytes) -> Mapping[str, Any]:
    try:
        text = prefix.decode("utf-8")
    except UnicodeDecodeError:
        raise AdapterError(
            "INVALID_REPORT_CONTENT",
            "provider report prefix is not valid UTF-8 JSON",
        ) from None
    key_match = re.search(r'"reportSpecification"\s*:', text)
    if key_match is None:
        raise AdapterError(
            "INVALID_REPORT_CONTENT",
            "provider report has no reportSpecification object",
        )
    value_start = key_match.end()
    while value_start < len(text) and text[value_start].isspace():
        value_start += 1
    try:
        specification, _ = json.JSONDecoder().raw_decode(
            text, value_start
        )
    except json.JSONDecodeError:
        raise AdapterError(
            "INVALID_REPORT_CONTENT",
            "provider reportSpecification is not readable JSON",
        ) from None
    if not isinstance(specification, dict):
        raise AdapterError(
            "INVALID_REPORT_CONTENT",
            "provider reportSpecification must be an object",
        )
    if re.search(r'"dataByDepartmentAndSearchTerm"\s*:\s*\[', text) is None:
        raise AdapterError(
            "INVALID_REPORT_CONTENT",
            "provider report has no dataByDepartmentAndSearchTerm array",
        )
    return specification


def _validate_provider_gzip_report(
    path: Path,
    *,
    country: str,
    data_start_time: str,
    max_logical_bytes: int,
) -> LogicalGzipReport:
    if max_logical_bytes <= 0 or max_logical_bytes > HARD_EXTRACTED_LIMIT:
        raise AdapterError(
            "SIZE_LIMIT_TOO_HIGH",
            f"logical report limit may not exceed {HARD_EXTRACTED_LIMIT} bytes",
        )
    try:
        compressed_size = path.stat().st_size
    except OSError as exc:
        raise AdapterError(
            "OUTPUT_UNREADABLE", f"cannot inspect staged report {path.name}"
        ) from exc
    ratio_limit = compressed_size * MAX_COMPRESSION_RATIO
    try:
        with path.open("rb") as raw:
            if raw.read(2) != b"\x1f\x8b":
                raise AdapterError(
                    "UNSUPPORTED_REPORT_CONTAINER",
                    "provider report is not a GZIP stream",
                )
        digest = hashlib.sha256()
        logical_size = 0
        prefix = bytearray()
        with gzip.open(path, "rb") as report:
            while True:
                chunk = report.read(DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                logical_size += len(chunk)
                if logical_size > max_logical_bytes:
                    raise AdapterError(
                        "EXTRACTED_FILE_TOO_LARGE",
                        f"logical report exceeds {max_logical_bytes} bytes",
                    )
                if logical_size > ratio_limit:
                    raise AdapterError(
                        "SUSPICIOUS_COMPRESSION_RATIO",
                        "provider report compression ratio exceeds the safety limit",
                    )
                digest.update(chunk)
                if len(prefix) < GZIP_PREFIX_LIMIT:
                    prefix.extend(
                        chunk[: GZIP_PREFIX_LIMIT - len(prefix)]
                    )
    except AdapterError:
        raise
    except (EOFError, OSError, gzip.BadGzipFile):
        raise AdapterError(
            "INVALID_GZIP",
            "provider report is a truncated or corrupt GZIP stream",
        ) from None
    specification = _parse_report_specification(bytes(prefix))
    report_options = specification.get("reportOptions")
    report_options = report_options if isinstance(report_options, Mapping) else {}
    period_start, period_end = _provider_period_bounds(data_start_time)
    marketplace_ids = specification.get("marketplaceIds")
    marketplace_ids = (
        marketplace_ids if isinstance(marketplace_ids, list) else []
    )
    expected_marketplace = {"US": "ATVPDKIKX0DER"}.get(
        _normalize_country(country)
    )
    if specification.get("reportType") != "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT":
        raise AdapterError(
            "UNEXPECTED_REPORT_TYPE",
            "provider payload is not an ABA Search Terms report",
        )
    if report_options.get("reportPeriod") != "WEEK":
        raise AdapterError(
            "UNEXPECTED_REPORT_PERIOD", "provider payload period must be WEEK"
        )
    if (
        specification.get("dataStartTime") != period_start
        or specification.get("dataEndTime") != period_end
    ):
        raise AdapterError(
            "REPORT_PERIOD_MISMATCH",
            "provider payload period does not match the requested Amazon week",
        )
    if expected_marketplace is None or marketplace_ids != [expected_marketplace]:
        raise AdapterError(
            "REPORT_COUNTRY_MISMATCH",
            "provider payload marketplace does not match the request",
        )
    end_date = date.fromisoformat(period_end)
    iso_year, iso_week, _ = end_date.isocalendar()
    return LogicalGzipReport(
        sha256=digest.hexdigest(),
        byte_size=logical_size,
        report_specification={
            "reportType": specification.get("reportType"),
            "reportOptions": {"reportPeriod": "WEEK"},
            "dataStartTime": period_start,
            "dataEndTime": period_end,
            "marketplaceIds": [expected_marketplace],
        },
        period_start=period_start,
        period_end=period_end,
        iso_week_key=f"{iso_year}-W{iso_week:02d}",
    )


def archive_provider_gzip_report(
    streamed: StreamedDownload,
    *,
    output_dir: Path,
    country: str,
    data_start_time: str,
    report_response: Mapping[str, Any],
    retrieved_at: str,
    max_logical_bytes: int,
) -> DownloadArtifacts:
    normalized_country = _normalize_country(country)
    normalized_start = _normalize_weekly_report_date(data_start_time)
    _validate_report_response_metadata(
        country=normalized_country,
        data_start_time=normalized_start,
        report_response=report_response,
    )
    if streamed.path.stat().st_size != streamed.byte_size:
        raise AdapterError(
            "TRUNCATED_DOWNLOAD",
            "staged report size changed before validation",
        )
    if _file_sha256(streamed.path) != streamed.sha256:
        raise AdapterError(
            "REPORT_SHA_MISMATCH",
            "staged report hash changed before validation",
        )
    logical = _validate_provider_gzip_report(
        streamed.path,
        country=normalized_country,
        data_start_time=normalized_start,
        max_logical_bytes=max_logical_bytes,
    )
    archive_root = (
        output_dir.expanduser().resolve()
        / "lingxing-aba"
        / normalized_country
        / normalized_start
    )
    archive_path = archive_root / f"{streamed.sha256}.json.gz"
    _adopt_immutable_file(
        streamed.path,
        archive_path,
        expected_sha256=streamed.sha256,
        expected_size=streamed.byte_size,
    )
    retrieval_event_id = hashlib.sha256(
        retrieved_at.encode("utf-8")
    ).hexdigest()[:16]
    metadata_path = (
        archive_root
        / f"{streamed.sha256}.{retrieval_event_id}.metadata.json"
    )
    metadata = _metadata_document(
        country=normalized_country,
        data_start_time=normalized_start,
        report_response=report_response,
        retrieved_at=retrieved_at,
        archive_path=archive_path,
        archive_sha256=streamed.sha256,
        archive_size=streamed.byte_size,
        report_path=archive_path,
        report_sha256=streamed.sha256,
        report_size=streamed.byte_size,
        source_member_name="provider-native-amazon-aba.json.gz",
        media_type="application/gzip",
        representation="PROVIDER_NATIVE_GZIP_JSON",
        provider_report_specification=logical.report_specification,
    )
    metadata["archive"].update(
        {
            "media_type": "application/gzip",
            "container_format": "GZIP",
            "file_extension": ".json.gz",
        }
    )
    metadata.pop("extracted_report", None)
    metadata["radar_input"] = {
        "path": str(archive_path),
        "sha256": streamed.sha256,
        "byte_size": streamed.byte_size,
        "media_type": "application/gzip",
        "representation": "PROVIDER_NATIVE_GZIP_JSON",
    }
    metadata["logical_payload"] = {
        "persisted": False,
        "media_type": "application/json",
        "sha256": logical.sha256,
        "byte_size": logical.byte_size,
        "report_type": "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT",
        "data_array": "dataByDepartmentAndSearchTerm",
    }
    metadata["report_period"] = {
        "calendar": "AMAZON_SUNDAY_SATURDAY",
        "period_start": logical.period_start,
        "period_end": logical.period_end,
        "iso_week_key": logical.iso_week_key,
        "iso_week_key_basis": "PERIOD_END",
        "binding_source": "PAYLOAD_REPORT_SPECIFICATION",
    }
    metadata_payload = (
        json.dumps(metadata, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")
    _write_immutable(metadata_path, metadata_payload)
    return DownloadArtifacts(
        zip_path=archive_path,
        report_path=archive_path,
        metadata_path=metadata_path,
        zip_sha256=streamed.sha256,
        report_sha256=streamed.sha256,
        metadata=metadata,
    )


def archive_report(
    zip_payload: bytes,
    *,
    output_dir: Path,
    country: str,
    data_start_time: str,
    report_response: Mapping[str, Any],
    retrieved_at: str,
    max_extracted_bytes: int,
) -> DownloadArtifacts:
    normalized_country = _normalize_country(country)
    normalized_start = _normalize_weekly_report_date(data_start_time)
    _validate_report_response_metadata(
        country=normalized_country,
        data_start_time=normalized_start,
        report_response=report_response,
    )
    member_name, report_payload = _safe_report_member(
        zip_payload,
        max_extracted_bytes=min(
            max_extracted_bytes,
            LEGACY_IN_MEMORY_LIMIT,
        ),
    )
    zip_sha = hashlib.sha256(zip_payload).hexdigest()
    report_sha = hashlib.sha256(report_payload).hexdigest()
    suffix = Path(member_name).suffix.lower()
    archive_root = (
        output_dir.expanduser().resolve()
        / "lingxing-aba"
        / normalized_country
        / normalized_start
    )
    zip_path = archive_root / f"{zip_sha}.zip"
    report_path = archive_root / f"{zip_sha}{suffix}"
    retrieval_event_id = hashlib.sha256(retrieved_at.encode("utf-8")).hexdigest()[:16]
    metadata_path = archive_root / f"{zip_sha}.{retrieval_event_id}.metadata.json"
    metadata = _metadata_document(
        country=normalized_country,
        data_start_time=normalized_start,
        report_response=report_response,
        retrieved_at=retrieved_at,
        archive_path=zip_path,
        archive_sha256=zip_sha,
        archive_size=len(zip_payload),
        report_path=report_path,
        report_sha256=report_sha,
        report_size=len(report_payload),
        source_member_name=member_name,
        media_type=(
            "text/csv"
            if suffix == ".csv"
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        representation="EXTRACTED_TABULAR_FILE",
    )
    metadata_payload = (
        json.dumps(metadata, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")
    _write_immutable(zip_path, zip_payload)
    _write_immutable(report_path, report_payload)
    _write_immutable(metadata_path, metadata_payload)
    return DownloadArtifacts(
        zip_path=zip_path,
        report_path=report_path,
        metadata_path=metadata_path,
        zip_sha256=zip_sha,
        report_sha256=report_sha,
        metadata=metadata,
    )


def fetch_weekly_aba(
    *,
    country: str,
    data_start_time: str,
    output_dir: Path,
    environ: Mapping[str, str] | None = None,
    transport: HttpTransport | None = None,
    timeout: float = 30.0,
    max_download_bytes: int = DEFAULT_DOWNLOAD_LIMIT,
    max_extracted_bytes: int = DEFAULT_EXTRACTED_LIMIT,
    now: Callable[[], datetime] | None = None,
    timestamp: int | None = None,
) -> DownloadArtifacts:
    """Fetch, validate, and immutably archive one weekly LingXing ABA report."""

    if timeout <= 0:
        raise AdapterError("INVALID_TIMEOUT", "timeout must be positive")
    if max_download_bytes <= 0 or max_extracted_bytes <= 0:
        raise AdapterError("INVALID_SIZE_LIMIT", "size limits must be positive")
    if (
        max_download_bytes > HARD_DOWNLOAD_LIMIT
        or max_extracted_bytes > HARD_EXTRACTED_LIMIT
    ):
        raise AdapterError(
            "SIZE_LIMIT_TOO_HIGH",
            "configured size limits exceed the adapter hard caps",
        )
    normalized_country = _normalize_country(country)
    normalized_start = _normalize_weekly_report_date(data_start_time)
    credentials = LingxingCredentials.from_env(environ)
    transport = UrllibTransport() if transport is None else transport
    token_value = request_access_token(
        credentials, transport=transport, timeout=timeout
    )
    report = request_aba_report(
        credentials,
        token_value,
        country=normalized_country,
        data_start_time=normalized_start,
        transport=transport,
        timeout=timeout,
        timestamp=timestamp,
    )
    clock = (lambda: datetime.now(timezone.utc)) if now is None else now
    retrieved_at = clock().astimezone(timezone.utc).isoformat()
    streaming_download = getattr(transport, "download_to_file", None)
    staging_root = _secure_directory(
        output_dir.expanduser().resolve() / "lingxing-aba" / ".staging"
    )
    staging_path = staging_root / f".download.{secrets.token_hex(12)}.partial"
    try:
        if callable(streaming_download):
            streamed = streaming_download(
                str(report["url"]),
                destination=staging_path,
                headers={
                    "Accept": "application/gzip, application/octet-stream",
                    "Accept-Encoding": "identity",
                    "User-Agent": "big-product-accessory-operator/lingxing-aba",
                },
                timeout=timeout,
                max_response_bytes=max_download_bytes,
            )
            if streamed.path != staging_path:
                raise AdapterError(
                    "OUTPUT_CONFLICT",
                    "streaming transport returned an unexpected staging path",
                )
            if (
                streamed.path.is_symlink()
                or not streamed.path.is_file()
                or streamed.path.stat().st_size != streamed.byte_size
            ):
                raise AdapterError(
                    "TRUNCATED_DOWNLOAD",
                    "streaming transport did not return the expected regular file",
                )
            _require_https(streamed.final_url, code="INSECURE_DOWNLOAD_URL")
            with streamed.path.open("rb") as handle:
                magic = handle.read(4)
            if magic.startswith(b"\x1f\x8b"):
                return archive_provider_gzip_report(
                    streamed,
                    output_dir=output_dir,
                    country=normalized_country,
                    data_start_time=normalized_start,
                    report_response=report,
                    retrieved_at=retrieved_at,
                    max_logical_bytes=max_extracted_bytes,
                )
            if magic.startswith(b"PK"):
                if streamed.byte_size > LEGACY_IN_MEMORY_LIMIT:
                    raise AdapterError(
                        "UNSUPPORTED_REPORT_CONTAINER",
                        "large provider ZIP delivery is not supported by the "
                        "legacy in-memory compatibility path",
                    )
                payload = streamed.path.read_bytes()
                streamed.path.unlink(missing_ok=True)
                return archive_report(
                    payload,
                    output_dir=output_dir,
                    country=normalized_country,
                    data_start_time=normalized_start,
                    report_response=report,
                    retrieved_at=retrieved_at,
                    max_extracted_bytes=max_extracted_bytes,
                )
            raise AdapterError(
                "UNSUPPORTED_REPORT_CONTAINER",
                "provider report must be GZIP JSON or a legacy ZIP export",
            )

        payload = download_report_zip(
            str(report["url"]),
            transport=transport,
            timeout=timeout,
            max_download_bytes=min(
                max_download_bytes,
                LEGACY_IN_MEMORY_LIMIT,
            ),
        )
        if payload.startswith(b"\x1f\x8b"):
            raise AdapterError(
                "STREAMING_REQUIRED",
                "provider-native GZIP reports require a streaming transport",
            )
        return archive_report(
            payload,
            output_dir=output_dir,
            country=normalized_country,
            data_start_time=normalized_start,
            report_response=report,
            retrieved_at=retrieved_at,
            max_extracted_bytes=max_extracted_bytes,
        )
    finally:
        staging_path.unlink(missing_ok=True)


def _normalize_country(value: str) -> str:
    country = value.strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise AdapterError(
            "INVALID_COUNTRY", "country must be a two-letter marketplace code"
        )
    return country


def _normalize_report_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise AdapterError(
            "INVALID_DATA_START_TIME", "data_start_time must be YYYY-MM-DD"
        ) from exc
    return parsed.isoformat()


def _normalize_weekly_report_date(value: str) -> str:
    normalized = _normalize_report_date(value)
    parsed = date.fromisoformat(normalized)
    if parsed.isoweekday() != 7:
        raise AdapterError(
            "INVALID_DATA_START_TIME",
            "data_start_time must be the Sunday start date of the Amazon week",
        )
    return normalized


def _week_bounds(week: str) -> tuple[str, str]:
    match = re.fullmatch(r"(\d{4})-?W(\d{1,2})", week.strip().upper())
    if match is None:
        raise AdapterError("INVALID_WEEK", "week must be YYYY-Www")
    try:
        monday = date.fromisocalendar(int(match.group(1)), int(match.group(2)), 1)
    except ValueError as exc:
        raise AdapterError("INVALID_WEEK", f"invalid ISO week {week!r}") from exc
    sunday_start = monday - timedelta(days=1)
    saturday_end = monday + timedelta(days=5)
    return sunday_start.isoformat(), saturday_end.isoformat()


def _validate_radar_period_binding(
    *,
    week: str,
    data_start_time: str,
    report_period: Any,
    context: str,
) -> None:
    if report_period != "WEEK":
        raise AdapterError(
            "UNEXPECTED_REPORT_PERIOD",
            f"{context} report_period must be WEEK",
        )
    normalized_start = _normalize_weekly_report_date(data_start_time)
    expected_start, _ = _week_bounds(week)
    if normalized_start != expected_start:
        raise AdapterError(
            "REPORT_PERIOD_MISMATCH",
            f"{context} Amazon-week Sunday start does not match {week}",
        )


def _load_radar_module() -> Any:
    module_path = Path(__file__).with_name("aba_weekly_radar.py")
    if not module_path.is_file():
        raise AdapterError(
            "RADAR_UNAVAILABLE", "aba_weekly_radar.py is not installed"
        )
    spec = importlib.util.spec_from_file_location(
        "big_product_accessory_aba_weekly_radar", module_path
    )
    if spec is None or spec.loader is None:
        raise AdapterError("RADAR_UNAVAILABLE", "cannot load ABA weekly radar")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def run_radar(
    artifacts: DownloadArtifacts,
    *,
    week: str,
    marketplace: str,
    output_dir: Path,
    history_dir: Path | None,
    full_export_declared: bool,
    run_id: str,
) -> Mapping[str, Any]:
    metadata = artifacts.metadata
    request_metadata = metadata.get("request")
    provider_metadata = metadata.get("provider_response")
    if not isinstance(request_metadata, Mapping) or not isinstance(
        provider_metadata, Mapping
    ):
        raise AdapterError(
            "REPORT_METADATA_MISSING",
            "LingXing archive metadata must contain request and provider_response",
        )
    for context, period_metadata in (
        ("LingXing request", request_metadata),
        ("LingXing provider response", provider_metadata),
    ):
        start = period_metadata.get("data_start_time")
        if not isinstance(start, str):
            raise AdapterError(
                "REPORT_METADATA_MISSING",
                f"{context} data_start_time is missing",
            )
        _validate_radar_period_binding(
            week=week,
            data_start_time=start,
            report_period=period_metadata.get("report_period"),
            context=context,
        )
    requested_country = str(request_metadata.get("country") or "").upper()
    provider_country = str(provider_metadata.get("country") or "").upper()
    if (
        requested_country != marketplace.upper()
        or provider_country != marketplace.upper()
    ):
        raise AdapterError(
            "REPORT_COUNTRY_MISMATCH",
            "LingXing metadata country does not match the radar marketplace",
        )
    report_metadata = metadata.get("radar_input")
    if not isinstance(report_metadata, Mapping):
        report_metadata = metadata.get("extracted_report")
    if not isinstance(report_metadata, Mapping):
        raise AdapterError(
            "REPORT_METADATA_MISSING",
            "LingXing metadata must bind the radar input",
        )
    declared_report_sha = report_metadata.get("sha256")
    if (
        declared_report_sha != artifacts.report_sha256
        or not artifacts.report_path.is_file()
        or _file_sha256(artifacts.report_path) != artifacts.report_sha256
    ):
        raise AdapterError(
            "REPORT_SHA_MISMATCH",
            "LingXing metadata does not match the radar input",
        )
    if not artifacts.metadata_path.is_file():
        raise AdapterError(
            "REPORT_METADATA_MISSING",
            "LingXing metadata artifact is missing",
        )
    metadata_payload = artifacts.metadata_path.read_bytes()
    try:
        archived_metadata = json.loads(metadata_payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AdapterError(
            "REPORT_METADATA_INVALID",
            "LingXing metadata artifact is not valid UTF-8 JSON",
        ) from exc
    if archived_metadata != metadata:
        raise AdapterError(
            "REPORT_METADATA_MISMATCH",
            "in-memory LingXing metadata does not match its immutable artifact",
        )
    metadata_sha256 = hashlib.sha256(metadata_payload).hexdigest()
    period_start = str(
        request_metadata.get("period_start")
        or request_metadata["data_start_time"]
    )
    period_end = str(
        request_metadata.get("period_end")
        or (date.fromisoformat(period_start) + timedelta(days=6)).isoformat()
    )
    period_binding = {
        "source": "LINGXING_METADATA",
        "week_key": week,
        "period_start": period_start,
        "period_end": period_end,
        "calendar": "AMAZON_SUNDAY_SATURDAY",
        "metadata_sha256": metadata_sha256,
    }

    radar_module = _load_radar_module()
    supported = getattr(radar_module, "SUPPORTED_PROVIDER_ADAPTERS", set())
    run_weekly = getattr(radar_module, "run_weekly_radar", None)
    supports_period_binding = bool(
        callable(run_weekly)
        and "provider_period_binding" in inspect.signature(run_weekly).parameters
    )
    if (
        PROVIDER_ADAPTER not in supported
        or not callable(run_weekly)
        or not supports_period_binding
    ):
        return {
            "status": "NOT_INVOKED",
            "reason": (
                "installed radar does not support the LingXing provider and "
                "verified period-binding contract"
            ),
            "next_command": [
                sys.executable,
                str(Path(__file__).with_name("aba_weekly_radar.py")),
                "radar",
                "--input",
                str(artifacts.report_path),
                "--week",
                week,
                "--marketplace",
                marketplace,
                "--output-dir",
                str(output_dir),
                "--run-id",
                run_id,
                "--provider-adapter",
                PROVIDER_ADAPTER,
            ],
        }
    snapshot, radar = run_weekly(
        artifacts.report_path,
        week=week,
        marketplace=marketplace,
        output_dir=output_dir,
        history_dir=history_dir,
        exported_at=str(artifacts.metadata["retrieved_at"]),
        full_export_declared=full_export_declared,
        provider_adapter=PROVIDER_ADAPTER,
        provider_period_binding=period_binding,
        run_id=run_id,
    )
    return {
        "status": "COMPLETED",
        "snapshot_id": snapshot.get("snapshot_id"),
        "snapshot_status": snapshot.get("status"),
        "radar_id": radar.get("radar_id"),
        "radar_status": radar.get("status"),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--country", default="US")
    parser.add_argument(
        "--data-start-time",
        required=True,
        help="YYYY-MM-DD Sunday start date of the requested Amazon week",
    )
    parser.add_argument("--archive-dir", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument(
        "--max-download-bytes", type=int, default=DEFAULT_DOWNLOAD_LIMIT
    )
    parser.add_argument(
        "--max-extracted-bytes", type=int, default=DEFAULT_EXTRACTED_LIMIT
    )
    parser.add_argument(
        "--run-radar",
        action="store_true",
        help="run aba_weekly_radar.py after the immutable download",
    )
    parser.add_argument("--week", help="required with --run-radar")
    parser.add_argument("--run-id", help="required with --run-radar")
    parser.add_argument("--radar-output-dir", type=Path)
    parser.add_argument("--history-dir", type=Path)
    parser.add_argument("--full-export-declared", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.run_radar and (
        not args.week or args.radar_output_dir is None or not args.run_id
    ):
        print(
            json.dumps(
                {
                    "ok": False,
                    "error_code": "RADAR_ARGUMENTS_REQUIRED",
                    "message": "--week, --run-id, and --radar-output-dir are required with --run-radar",
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2
    try:
        if args.run_radar:
            _validate_radar_period_binding(
                week=args.week,
                data_start_time=args.data_start_time,
                report_period="WEEK",
                context="CLI request",
            )
        artifacts = fetch_weekly_aba(
            country=args.country,
            data_start_time=args.data_start_time,
            output_dir=args.archive_dir,
            timeout=args.timeout,
            max_download_bytes=args.max_download_bytes,
            max_extracted_bytes=args.max_extracted_bytes,
        )
        result: dict[str, Any] = {
            "ok": True,
            "origin_system": ORIGIN_SYSTEM,
            "provider_adapter": PROVIDER_ADAPTER,
            "zip_path": str(artifacts.zip_path),
            "zip_sha256": artifacts.zip_sha256,
            "report_path": str(artifacts.report_path),
            "report_sha256": artifacts.report_sha256,
            "metadata_path": str(artifacts.metadata_path),
        }
        if args.run_radar:
            result["radar"] = run_radar(
                artifacts,
                week=args.week,
                marketplace=args.country,
                output_dir=args.radar_output_dir,
                history_dir=args.history_dir,
                full_export_declared=args.full_export_declared,
                run_id=args.run_id,
            )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except AdapterError as exc:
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
