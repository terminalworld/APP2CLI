from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import importlib
from typing import Any


BARCODE_TYPES = {
    "qrcode": 0,
    "qr code": 0,
    "qr": 0,
    "barcode": 1,
    "code128": 1,
}
ERROR_CORRECTION_LEVELS = frozenset({1, 2, 3, 4})


class BarcodeGenerationError(ValueError):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class GeneratedBarcode:
    svg: bytes
    payload: str
    barcode_type: int
    error_correction: int
    border: int


def normalize_barcode_type(value: Any) -> int:
    if isinstance(value, bool):
        raise BarcodeGenerationError(
            "invalid_argument", "barcode type must not be boolean"
        )
    if isinstance(value, int):
        if value in (0, 1):
            return value
        raise BarcodeGenerationError(
            "invalid_argument", "barcode type must equal 0 or 1"
        )
    if isinstance(value, str):
        normalized = BARCODE_TYPES.get(value.strip().lower())
        if normalized is not None:
            return normalized
    raise BarcodeGenerationError(
        "invalid_argument",
        "barcode type must be QRCode/QR/Barcode/Code128 or numeric 0/1",
    )


def _validate_request(
    *,
    payload: Any,
    barcode_type: Any,
    error_correction: Any,
    border: Any,
) -> tuple[str, int, int, int]:
    if not isinstance(payload, str) or not payload:
        raise BarcodeGenerationError(
            "invalid_argument", "barcode payload must be a non-empty string"
        )
    if len(payload.encode("utf-8")) > 4096:
        raise BarcodeGenerationError(
            "invalid_argument", "barcode payload exceeds 4096 UTF-8 bytes"
        )
    normalized_type = normalize_barcode_type(barcode_type)
    if (
        isinstance(error_correction, bool)
        or not isinstance(error_correction, int)
        or error_correction not in ERROR_CORRECTION_LEVELS
    ):
        raise BarcodeGenerationError(
            "invalid_argument",
            "error_correction must be one of LibreOffice levels 1, 2, 3, 4",
        )
    if (
        isinstance(border, bool)
        or not isinstance(border, int)
        or not 0 <= border <= 100
    ):
        raise BarcodeGenerationError(
            "invalid_argument", "border must be an integer between 0 and 100"
        )
    return payload, normalized_type, error_correction, border


def _generate_qr(
    payload: str, *, error_correction: int, border: int
) -> bytes:
    try:
        qrcode = importlib.import_module("qrcode")
        svg_module = importlib.import_module("qrcode.image.svg")
    except ImportError as error:
        raise BarcodeGenerationError(
            "dependency_unavailable",
            "qrcode==8.2 is required for QR SVG generation",
        ) from error
    levels = {
        1: qrcode.constants.ERROR_CORRECT_L,
        2: qrcode.constants.ERROR_CORRECT_M,
        3: qrcode.constants.ERROR_CORRECT_Q,
        4: qrcode.constants.ERROR_CORRECT_H,
    }
    qr = qrcode.QRCode(
        error_correction=levels[error_correction],
        border=border,
        box_size=10,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    image = qr.make_image(image_factory=svg_module.SvgPathImage)
    output = BytesIO()
    image.save(output)
    return output.getvalue()


def _generate_code128(payload: str, *, border: int) -> bytes:
    try:
        barcode = importlib.import_module("barcode")
        writer_module = importlib.import_module("barcode.writer")
    except ImportError as error:
        raise BarcodeGenerationError(
            "dependency_unavailable",
            "python-barcode==0.16.1 is required for Code128 SVG generation",
        ) from error
    output = BytesIO()
    barcode.Code128(payload, writer=writer_module.SVGWriter()).write(
        output,
        options={
            "quiet_zone": float(border),
            "write_text": False,
        },
    )
    return output.getvalue()


def generate_barcode_svg(
    *,
    payload: Any,
    barcode_type: Any,
    error_correction: Any = 1,
    border: Any = 1,
) -> GeneratedBarcode:
    payload, type_id, ecc, normalized_border = _validate_request(
        payload=payload,
        barcode_type=barcode_type,
        error_correction=error_correction,
        border=border,
    )
    svg = (
        _generate_qr(
            payload,
            error_correction=ecc,
            border=normalized_border,
        )
        if type_id == 0
        else _generate_code128(payload, border=normalized_border)
    )
    if not svg or b"<svg" not in svg[:2048]:
        raise BarcodeGenerationError(
            "generation_failed", "barcode generator did not return an SVG document"
        )
    return GeneratedBarcode(
        svg=svg,
        payload=payload,
        barcode_type=type_id,
        error_correction=ecc,
        border=normalized_border,
    )


__all__ = [
    "BARCODE_TYPES",
    "BarcodeGenerationError",
    "GeneratedBarcode",
    "generate_barcode_svg",
    "normalize_barcode_type",
]
