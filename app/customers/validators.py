"""Annex-B field validation (design v2, "Customer form and IDs")."""

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from PIL import Image

# 13 digits, or 5-7-1 with both dashes (never only one).
CNIC_RE = re.compile(r"^(\d{5})(-?)(\d{7})\2(\d)$")
NTN_RE = re.compile(r"^\d{7}-\d$")
# After removing dashes/spaces: 03XXXXXXXXX, 923XXXXXXXXX or +923XXXXXXXXX.
MOBILE_RE = re.compile(r"^(?:\+92|92|0)(3\d{9})$")
LAT_RANGE = (Decimal(23), Decimal(37))
LNG_RANGE = (Decimal(60), Decimal(78))


def _match(regex, value, message):
    if not regex.fullmatch(value or ""):
        raise ValidationError(message)
    return value


def validate_cnic(value):
    """'3520212345671' or '35202-1234567-1' -> stored as '35202-1234567-1'."""
    found = CNIC_RE.fullmatch(value or "")
    if not found:
        raise ValidationError("CNIC must have 13 digits, e.g. 3520212345671.")
    return f"{found[1]}-{found[3]}-{found[4]}"


def validate_ntn(value):
    return _match(NTN_RE, value, "NTN must look like 1234567-8.")


def validate_mobile(value):
    """'03001234567', '0300-1234567', '+923001234567' -> stored as '03001234567'."""
    found = MOBILE_RE.fullmatch((value or "").replace("-", "").replace(" ", ""))
    if not found:
        raise ValidationError("Mobile must be 11 digits starting with 03, e.g. 03001234567.")
    return f"0{found[1]}"


def _in_range(value, bounds, label):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValidationError(f"{label} must be a number.") from None
    if not bounds[0] <= number <= bounds[1]:
        raise ValidationError(f"{label} must be between {bounds[0]} and {bounds[1]}.")
    return number


def validate_latitude(value):
    return _in_range(value, LAT_RANGE, "Latitude")


def validate_longitude(value):
    return _in_range(value, LNG_RANGE, "Longitude")


COORD_STEP = Decimal("0.00000001")  # 8 decimals, about 1 mm; the model stores exactly this
_COORDS_RE = re.compile(r"\s*(-?\d{1,3}(?:\.\d+)?)\s*[,;\s]\s*(-?\d{1,3}(?:\.\d+)?)\s*")


def parse_coordinates(text):
    """'31.559527677577364, 74.40083746190392' (as copied from Google Maps) -> (latitude, longitude), 8 decimals.

    Pakistan's latitude (23-37) and longitude (60-78) ranges do not overlap, so a swapped pair is put right.
    """
    match = _COORDS_RE.fullmatch(text or "")
    if not match:
        raise ValidationError("Paste latitude, longitude from Google Maps, e.g. 31.559527677577364, 74.40083746190392.")
    first, second = Decimal(match[1]), Decimal(match[2])
    if LNG_RANGE[0] <= first <= LNG_RANGE[1] and LAT_RANGE[0] <= second <= LAT_RANGE[1]:
        first, second = second, first
    latitude, longitude = validate_latitude(first), validate_longitude(second)
    return latitude.quantize(COORD_STEP, ROUND_HALF_UP), longitude.quantize(COORD_STEP, ROUND_HALF_UP)


def normalize_mac(value):
    """'aa-bb-cc-dd-ee-ff', 'aabb.ccdd.eeff', 'AABBCCDDEEFF' -> 'AA:BB:CC:DD:EE:FF'; '' stays ''."""
    if not value:
        return ""
    digits = re.sub(r"[\s:.\-]", "", value).upper()
    if not re.fullmatch(r"[0-9A-F]{12}", digits):
        raise ValidationError("MAC address must have 12 hex digits, e.g. AA:BB:CC:DD:EE:FF.")
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


KYC_MAX_BYTES = 5 * 1024 * 1024
KYC_MAX_PIXELS = 40_000_000  # a small file can still declare huge dimensions and freeze the viewer's browser
_IMAGE_EXT = {"JPEG": ".jpg", "PNG": ".png"}


def validate_kyc_file(upload):
    """CNIC picture: JPEG/PNG (checked by Pillow) or PDF (checked by its %PDF- header), at most 5 MB.

    Returns the extension that matches the content; the client's file name and content type are ignored.
    """
    if upload.size > KYC_MAX_BYTES:
        raise ValidationError("File is larger than 5 MB.")
    upload.seek(0)
    head = upload.read(5)
    upload.seek(0)
    if head == b"%PDF-":
        return ".pdf"
    pixels = 0
    try:
        with Image.open(upload) as image:
            kind = image.format
            pixels = image.width * image.height  # from the header; verify() does not decode
            image.verify()
    except Exception:  # Pillow raises many types for broken or hostile files
        kind = None
    finally:
        upload.seek(0)
    if kind not in _IMAGE_EXT:
        raise ValidationError("Upload a JPEG, PNG or PDF file.")
    if pixels > KYC_MAX_PIXELS:
        raise ValidationError("Picture is too large in size (over 40 megapixels). Take it again at normal size.")
    return _IMAGE_EXT[kind]
