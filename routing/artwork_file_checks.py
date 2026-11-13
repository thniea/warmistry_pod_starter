"""On-demand artwork file inspection for staff. No permanent storage or URLs fetched.

This is only a *technical preflight*, never approval of printer artwork.
Max 8 MiB, max 40 megapixels, no SVG, archive or executable files.
PNG/JPEG is decoded locally; PDF's structure and page size are inspected,
but embedded assets/printability cannot be established from PDF metadata.
"""
from decimal import Decimal
from io import BytesIO
import warnings

from django import forms
from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000
SUPPORTED = {"PNG", "JPEG", "PDF"}


class ArtworkInspectionError(ValueError):
    pass


class ArtworkCheckForm(forms.Form):
    """Operator-provided target size, NOT merchant-approved printer specs."""
    artwork = forms.FileField(
        label="File PNG, JPEG hoặc PDF (tối đa 8 MB)",
        widget=forms.ClearableFileInput(attrs={
            "accept": ".png,.jpg,.jpeg,.pdf",
        }),
    )
    provider = forms.ChoiceField(
        choices=[
            ("PRINTIFY", "Printify"),
            ("DREAMSHIP", "Dreamship"),
            ("PRINTWAY", "Printway"),
        ],
        label="Nhà in cần đối chiếu",
    )
    target_width_mm = forms.DecimalField(
        label="Chiều rộng vùng in dự kiến (mm)",
        min_value=Decimal("1"), max_value=Decimal("1000"),
        decimal_places=2, max_digits=6,
    )
    target_height_mm = forms.DecimalField(
        label="Chiều cao vùng in dự kiến (mm)",
        min_value=Decimal("1"), max_value=Decimal("1000"),
        decimal_places=2, max_digits=6,
    )
    min_dpi = forms.IntegerField(
        label="DPI hiệu dụng tối thiểu để so sánh (tham chiếu)",
        min_value=72, max_value=1200,
        initial=300,
    )

    def clean_artwork(self):
        upload = self.cleaned_data["artwork"]
        if upload.size <= 0 or upload.size > MAX_BYTES:
            raise forms.ValidationError(
                "File phải lớn hơn 0 và không vượt quá 8 MB."
            )
        return upload


def _file_kind(blob):
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if blob.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if blob.startswith(b"%PDF-"):
        return "PDF"
    raise ArtworkInspectionError(
        "Chỉ hỗ trợ file thực PNG, JPEG hoặc PDF. Không tin đuôi file."
    )


def inspect_raster_metadata(blob, kind):
    """Decode a bounded single-frame PNG/JPEG, independent of print dimensions."""
    if kind not in ("PNG", "JPEG") or not blob or len(blob) > MAX_BYTES:
        raise ArtworkInspectionError("File ảnh không hợp lệ hoặc vượt giới hạn.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(blob)) as image:
                if image.format != kind:
                    raise ArtworkInspectionError("Nội dung ảnh không khớp định dạng.")
                width_px, height_px = image.size
                if (width_px < 1 or height_px < 1
                        or width_px * height_px > MAX_PIXELS):
                    raise ArtworkInspectionError("Ảnh có số pixel vượt giới hạn an toàn.")
                if getattr(image, "n_frames", 1) != 1:
                    raise ArtworkInspectionError("Không chấp nhận ảnh động/đa khung.")
                mode = image.mode
                dpi_info = image.info.get("dpi")
                has_icc = bool(image.info.get("icc_profile"))
                image.verify()
            # A separate open/load verifies pixel decoding (not just the header).
            with Image.open(BytesIO(blob)) as image:
                image.load()
    except ArtworkInspectionError:
        raise
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise ArtworkInspectionError(
            "Không đọc được ảnh hoặc dữ liệu ảnh bị hỏng/không an toàn."
        ) from exc

    return {
        "format": kind, "width_px": width_px, "height_px": height_px,
        "image_mode": mode, "metadata_dpi": (
            [round(float(x), 1) for x in dpi_info[:2]]
            if isinstance(dpi_info, (tuple, list)) and len(dpi_info) >= 2
            else None
        ),
        "icc_present": has_icc,
    }


def _inspect_image(blob, kind, width_mm, height_mm, min_dpi):
    metadata = inspect_raster_metadata(blob, kind)
    width_px, height_px = metadata["width_px"], metadata["height_px"]
    mode, has_icc = metadata["image_mode"], metadata["icc_present"]
    # mm per inch 25.4. Compute the *effective* DPI of actual pixels
    # at the user-entered target size; never trust metadata-only DPI.
    effective_x = Decimal(width_px) * Decimal("25.4") / width_mm
    effective_y = Decimal(height_px) * Decimal("25.4") / height_mm
    pass_basic = min(effective_x, effective_y) >= min_dpi
    flags = []
    if not pass_basic:
        flags.append("Pixel không đủ cho ngưỡng DPI tham chiếu nhập vào.")
    if mode in ("CMYK", "P", "1", "L"):
        flags.append("Cần kiểm tra chế độ màu/độ trong suốt theo yêu cầu nhà in.")
    if not has_icc:
        flags.append("Không tìm thấy ICC profile trong metadata, cần đối chiếu màu.")
    flags.extend([
        "Chưa xác minh vùng in thực tế, bleed, crop và thiết kế Teeinblue.",
        "Các ngưỡng kỹ thuật do người kiểm tra nhập, KHÔNG phải spec nhà in được xác minh.",
    ])
    return {
        **metadata,
        "effective_dpi_x": round(float(effective_x), 1),
        "effective_dpi_y": round(float(effective_y), 1),
        "page_count": None,
        "basic_pixel_check": "PASS_BASIC" if pass_basic else "BELOW_THRESHOLD",
        "notes": flags,
    }


def _inspect_pdf(blob, width_mm, height_mm, min_dpi):
    try:
        reader = PdfReader(BytesIO(blob), strict=True)
        if reader.is_encrypted:
            raise ArtworkInspectionError("PDF mã hóa không được hỗ trợ.")
        page_count = len(reader.pages)
        if page_count != 1:
            raise ArtworkInspectionError("PDF phải có đúng một trang để kiểm tra.")
        page = reader.pages[0]
        width_pt = float(page.mediabox.width)
        height_pt = float(page.mediabox.height)
        if not (1 <= width_pt <= 14400 and 1 <= height_pt <= 14400):
            raise ArtworkInspectionError("Kích thước trang PDF không hợp lệ.")
    except ArtworkInspectionError:
        raise
    except (PdfReadError, OSError, ValueError, TypeError, KeyError, OverflowError,
            RecursionError) as exc:
        raise ArtworkInspectionError("PDF không hợp lệ hoặc không đọc được cấu trúc.") from exc
    page_width_mm = width_pt * 25.4 / 72
    page_height_mm = height_pt * 25.4 / 72
    return {
        "format": "PDF", "width_px": None, "height_px": None,
        "image_mode": "Không thể xác định từ media box",
        "metadata_dpi": None, "icc_present": None,
        "effective_dpi_x": None, "effective_dpi_y": None,
        "page_count": page_count,
        "page_width_mm": round(page_width_mm, 2),
        "page_height_mm": round(page_height_mm, 2),
        "basic_pixel_check": "MANUAL_REVIEW",
        "notes": [
            "PDF chỉ được kiểm tra cấu trúc và kích thước trang, không phân tích ảnh in bên trong.",
            "Không thể suy ra DPI raster thực từ kích thước trang PDF.",
            "Cần kiểm tra bleed, font, vector, ICC, vùng in và print-ready bằng công cụ chuyên dụng.",
            "Ngưỡng kích thước/DPI được nhập thủ công, không xác nhận là spec nhà in.",
        ],
    }


def inspect_uploaded_artwork(upload, width_mm, height_mm, min_dpi):
    """Consume a staff-uploaded file in memory; do not retain bytes or filename."""
    if not all(isinstance(v, Decimal) for v in (width_mm, height_mm)):
        raise ArtworkInspectionError("Cần cung cấp kích thước mục tiêu hợp lệ.")
    if (not (Decimal("1") <= width_mm <= Decimal("1000"))
            or not (Decimal("1") <= height_mm <= Decimal("1000"))
            or not isinstance(min_dpi, int) or not 72 <= min_dpi <= 1200):
        raise ArtworkInspectionError("Kích thước hoặc DPI tham chiếu không hợp lệ.")
    if upload.size <= 0 or upload.size > MAX_BYTES:
        raise ArtworkInspectionError("File vượt giới hạn 8 MB hoặc rỗng.")
    blob = upload.read(MAX_BYTES + 1)
    if not blob or len(blob) > MAX_BYTES:
        raise ArtworkInspectionError("File vượt giới hạn 8 MB hoặc rỗng.")
    kind = _file_kind(blob)
    if kind in ("PNG", "JPEG"):
        measurement = _inspect_image(blob, kind, width_mm, height_mm, min_dpi)
    else:
        measurement = _inspect_pdf(blob, width_mm, height_mm, min_dpi)
    return {
        **measurement,
        "target_width_mm": float(width_mm),
        "target_height_mm": float(height_mm),
        "min_dpi": min_dpi,
        "bytes_checked": len(blob),
        "file_saved": False,
        "file_sent": False,
        "downloaded_from_url": False,
        "print_ready": False,
        "provider_approved": False,
        "status": "TECHNICAL_PRECHECK_ONLY",
    }
