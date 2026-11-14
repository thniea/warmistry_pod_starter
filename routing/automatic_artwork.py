"""Opt-in, read-only artwork preflight from a stored Shopify design reference.

Never accept a URL from the request, a mockup URL, a redirect, or credentials.
Use exact operator-approved CDN hosts, check every DNS answer and pin the
connection to a public address with TLS verification for the original host.
No file bytes or URLs are returned to the UI or saved. No provider order writes.
"""
import hashlib
import ipaddress
import os
import re
import socket
import time
from urllib.parse import urlsplit

import certifi
import urllib3

from .artwork_file_checks import (
    ArtworkInspectionError, MAX_BYTES, _file_kind, inspect_raster_metadata,
)
from .mapping_matrix import PROVIDER_CODES
from .dreamship_catalog import inspect_dreamship_item
from .mapping_quality import assess_mapping, inspect_mapping_catalog_readonly
from .models import ProviderProductMapping
from .printify_catalog import BASE, _headers, _positive_id, _safe
from .provider_api import ProviderProbeError, _get_json
from .staging_routing import evaluate_staging_routing_line


class AutoArtworkError(ValueError):
    pass


def _hostname(value):
    try:
        p = urlsplit(value or "")
        host = p.hostname or ""
        if (
            p.scheme != "https" or p.username is not None or p.password is not None
            or p.port not in (None, 443) or p.fragment
            or not p.path.startswith("/") or len(value) > 2000
            or any(ord(c) < 33 or ord(c) > 126 for c in value)
            or "\\" in value
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", host)
            or "." not in host or ".." in host
        ):
            return ""
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return host
        return ""  # DNS names only, no IP literals.
    except (ValueError, TypeError):
        return ""


def allowed_hosts():
    # Never accept wildcards or arbitrary URL strings.
    return {h.strip().lower() for h in os.getenv(
        "ARTWORK_TRUSTED_HOSTS", ""
    ).split(",") if re.fullmatch(
        r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?", h.strip()
    ) and "." in h and ".." not in h}


def reference_status(line):
    host = _hostname(line.design_url)
    if not line.design_url:
        state = "PREVIEW_ONLY" if line.customization_image_url else "MISSING"
    elif not host:
        state = "INVALID_REFERENCE"
    elif host not in allowed_hosts():
        state = "HOST_NOT_APPROVED"
    else:
        state = "REFERENCE_ALLOWED"
    return {"host": host, "status": state, "can_fetch": state == "REFERENCE_ALLOWED"}


def _public_addresses(host):
    try:
        records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        addresses = sorted({str(ipaddress.ip_address(r[4][0])) for r in records})
    except (OSError, ValueError) as exc:
        raise AutoArtworkError("Không phân giải được host file thiết kế.") from exc
    if not addresses:
        raise AutoArtworkError("Host không có địa chỉ IP.")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if (not ip.is_global or ip.is_multicast or ip.is_reserved
                or ip.is_loopback or ip.is_link_local or ip.is_unspecified
                or getattr(ip, "ipv4_mapped", None) is not None):
            raise AutoArtworkError("Nguồn file có địa chỉ mạng không công khai; đã chặn.")
    return addresses


def _download_design(url):
    host = _hostname(url)
    if not host or host not in allowed_hosts():
        raise AutoArtworkError("Host file chưa được cho phép trong ARTWORK_TRUSTED_HOSTS.")
    p = urlsplit(url)
    addresses = _public_addresses(host)
    # Direct HTTPS to a validated IP, no environment proxy, no DNS re-resolution.
    # TLS SNI and certificate checks still use the original approved hostname.
    pool = urllib3.HTTPSConnectionPool(
        addresses[0], port=443, assert_hostname=host, server_hostname=host,
        cert_reqs="CERT_REQUIRED", ca_certs=certifi.where(),
        timeout=urllib3.Timeout(connect=5, read=5), retries=False,
    )
    response = None
    deadline = time.monotonic() + 20
    try:
        path = p.path + (("?" + p.query) if p.query else "")
        response = pool.urlopen(
            "GET", path, headers={
                "Host": host, "Accept": "image/png,image/jpeg,application/octet-stream",
                "Accept-Encoding": "identity", "User-Agent": "Warmistry-POD/1.0",
            }, redirect=False, retries=False, preload_content=False,
            decode_content=False,
        )
        if response.status != 200:
            raise AutoArtworkError(
                f"File trả HTTP {response.status}; không theo redirect. "
                "File có thể chưa render xong hoặc link đã hết hạn."
            )
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise AutoArtworkError("Không chấp nhận nội dung nén từ nguồn file.")
        content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if content_type not in ("image/png", "image/jpeg", "application/octet-stream"):
            raise AutoArtworkError("Nguồn không trả PNG/JPEG; không tải nội dung khác.")
        length = response.headers.get("Content-Length")
        if length is not None and (not length.isdecimal() or not 0 < int(length) <= MAX_BYTES):
            raise AutoArtworkError("File rỗng hoặc vượt giới hạn 8 MB.")
        blob = bytearray()
        while len(blob) <= MAX_BYTES:
            if time.monotonic() > deadline:
                raise AutoArtworkError("Hết thời gian đọc file.")
            chunk = response.read(min(65536, MAX_BYTES + 1 - len(blob)), decode_content=False)
            if not chunk:
                break
            blob.extend(chunk)
        if not blob or len(blob) > MAX_BYTES:
            raise AutoArtworkError("File rỗng hoặc vượt giới hạn 8 MB.")
        if length is not None and len(blob) != int(length):
            raise AutoArtworkError("File trả về không đủ số byte đã khai báo.")
        return bytes(blob)
    except (urllib3.exceptions.HTTPError, OSError, ValueError) as exc:
        if isinstance(exc, AutoArtworkError):
            raise
        raise AutoArtworkError("Không thể tải file thiết kế qua HTTPS an toàn.") from exc
    finally:
        if response is not None:
            response.close()
        pool.close()


def inspect_stored_design(line):
    ref = reference_status(line)
    if not ref["can_fetch"]:
        raise AutoArtworkError(
            "Chưa có file in HTTPS thuộc host đã được xác nhận; không dùng ảnh xem trước."
        )
    blob = _download_design(line.design_url)
    try:
        kind = _file_kind(blob)
        if kind not in ("PNG", "JPEG"):
            raise ArtworkInspectionError("Tự động chỉ hỗ trợ PNG/JPEG; PDF kiểm tra thủ công.")
        result = inspect_raster_metadata(blob, kind)
    except ArtworkInspectionError as exc:
        raise AutoArtworkError(str(exc)) from exc
    return {
        **result, "bytes_checked": len(blob), "sha256": hashlib.sha256(blob).hexdigest(),
        "print_ready": False, "file_saved": False,
    }


def _printify_area(mapping):
    blueprint = _positive_id(mapping.catalog_item_id, "Blueprint ID")
    provider = _positive_id(mapping.print_provider_id, "Print Provider ID")
    variant = _positive_id(mapping.variant_id, "Variant ID")
    payload = _get_json(
        f"{BASE}/blueprints/{blueprint}/print_providers/{provider}/variants.json",
        _headers(), params={"show-out-of-stock": 1},
    )
    rows = payload.get("variants") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ProviderProbeError("Printify trả cấu trúc variants không hợp lệ.")
    selected = [r for r in rows if isinstance(r, dict) and r.get("id") == variant]
    if len(selected) != 1:
        raise ProviderProbeError("Không tìm thấy duy nhất Variant ID trong catalog nhà in.")
    row = selected[0]
    placeholders = row.get("placeholders")
    if not isinstance(placeholders, list):
        raise ProviderProbeError("Variant chưa trả danh sách vùng in.")
    areas = []
    for area in placeholders:
        if not isinstance(area, dict):
            continue
        w, h = area.get("width"), area.get("height")
        pos = area.get("position")
        if (
            not isinstance(pos, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", pos)
            or type(w) is not int or type(h) is not int
            or not 1 <= w <= 100000 or not 1 <= h <= 100000
        ):
            continue
        areas.append({"position": pos, "width_px": w, "height_px": h,
                      "decoration": _safe(area.get("decoration_method"), 60)})
    matches = [a for a in areas if a["position"] == mapping.print_area_key.strip()]
    return {
        "provider": "PRINTIFY", "variant": _safe(row.get("title"), 130),
        "blueprint_id": blueprint, "provider_id": provider, "variant_id": variant,
        "area": matches[0] if len(matches) == 1 else None, "areas": areas[:50],
        "status": "CATALOG_AREA_FOUND" if len(matches) == 1 else "AREA_UNCONFIRMED",
        "unit": "px", "can_send": False,
    }


def line_context(line):
    evaluation = evaluate_staging_routing_line(line)
    mappings = {m.provider.code: m for m in ProviderProductMapping.objects.filter(
        source_sku=line.fulfilled_sku.strip(), source_variant=line.variant_title.strip(),
        provider__code__in=PROVIDER_CODES,
    ).select_related("provider")}
    return {
        "reference": reference_status(line), "evaluation": evaluation,
        "mappings": [assess_mapping(mappings.get(code), code) for code in PROVIDER_CODES],
        "selected_provider": evaluation["selected_provider"],
    }


def run_preflight(line, provider_code, *, check_file=True, check_catalog=True):
    """Inspect selected provider only; this never changes ORIGINAL/OVERRIDE."""
    if provider_code not in PROVIDER_CODES:
        raise AutoArtworkError("Chọn một nhà in cần đối chiếu.")
    result = {"file": None, "catalog": None, "file_error": "", "catalog_error": "",
              "comparison": "NOT_TESTED", "can_send": False}
    mapping = ProviderProductMapping.objects.filter(
        source_sku=line.fulfilled_sku.strip(), source_variant=line.variant_title.strip(),
        provider__code=provider_code,
    ).select_related("provider").first()
    if check_catalog:
        try:
            if not mapping:
                raise ProviderProbeError("Chưa có mapping đúng SKU + biến thể + nhà in.")
            if provider_code == "PRINTIFY":
                result["catalog"] = _printify_area(mapping)
            elif provider_code == "PRINTWAY":
                result["catalog"] = inspect_mapping_catalog_readonly(mapping)
                # Printway's existing parser does not establish dimensional units.
                # Never infer px or mm from its raw width/height fields.
            else:
                result["catalog"] = inspect_dreamship_item(mapping)
        except ProviderProbeError as exc:
            result["catalog_error"] = str(exc)
    if check_file:
        try:
            result["file"] = inspect_stored_design(line)
        except AutoArtworkError as exc:
            result["file_error"] = str(exc)
    area = (result["catalog"] or {}).get("area")
    file = result["file"]
    if area and file:
        result["comparison"] = (
            "MEETS_CATALOG_PIXEL_SIZE" if file["width_px"] >= area["width_px"]
            and file["height_px"] >= area["height_px"] else "BELOW_CATALOG_PIXEL_SIZE"
        )
    return result
