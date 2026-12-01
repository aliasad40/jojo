"""Annex-B field validation (design v2, "Customer form and IDs")."""

import re
from decimal import Decimal, InvalidOperation
from urllib.parse import unquote

from django.core.exceptions import ValidationError

CNIC_RE = re.compile(r"^\d{5}-\d{7}-\d$")
NTN_RE = re.compile(r"^\d{7}-\d$")
MOBILE_RE = re.compile(r"^03\d{2}-\d{7}$")
LAT_RANGE = (Decimal(23), Decimal(37))
LNG_RANGE = (Decimal(60), Decimal(78))


def _match(regex, value, message):
    if not regex.fullmatch(value or ""):
        raise ValidationError(message)
    return value


def validate_cnic(value):
    return _match(CNIC_RE, value, "CNIC must look like 12345-1234567-1.")


def validate_ntn(value):
    return _match(NTN_RE, value, "NTN must look like 1234567-8.")


def validate_mobile(value):
    return _match(MOBILE_RE, value, "Mobile must look like 0300-1234567.")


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


def normalize_mac(value):
    """'aa-bb-cc-dd-ee-ff', 'aabb.ccdd.eeff', 'AABBCCDDEEFF' -> 'AA:BB:CC:DD:EE:FF'; '' stays ''."""
    if not value:
        return ""
    digits = re.sub(r"[\s:.\-]", "", value).upper()
    if not re.fullmatch(r"[0-9A-F]{12}", digits):
        raise ValidationError("MAC address must have 12 hex digits, e.g. AA:BB:CC:DD:EE:FF.")
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


_NUM = r"(-?\d{1,3}(?:\.\d+)?)"
# Order matters: the place pin (!3d/!4d) is more exact than the map viewport centre (@).
_MAPS_PATTERNS = [
    re.compile(rf"!3d{_NUM}!4d{_NUM}"),
    re.compile(rf"[?&](?:q|query|ll|destination)=(?:loc:)?{_NUM},\s*\+?{_NUM}"),
    re.compile(rf"@{_NUM},{_NUM}"),
]


def parse_maps_link(url):
    """Google Maps link -> (lat, lng) as Decimal with 6 places, or None if no coordinates are in the link.

    Short links (maps.app.goo.gl) carry no coordinates; the user must paste the full link.
    """
    text = unquote(url or "")
    for pattern in _MAPS_PATTERNS:
        found = pattern.search(text)
        if found:
            q = Decimal("0.000001")
            return Decimal(found.group(1)).quantize(q), Decimal(found.group(2)).quantize(q)
    return None
