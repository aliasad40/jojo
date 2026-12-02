from decimal import Decimal
from io import BytesIO

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from customers.validators import (
    normalize_mac,
    validate_cnic,
    validate_kyc_file,
    validate_latitude,
    validate_longitude,
    validate_mobile,
    validate_ntn,
)


@pytest.mark.parametrize(
    "value, stored",
    [("35202-1234567-1", "35202-1234567-1"), ("3520212345671", "35202-1234567-1"),
     ("00000-0000000-0", "00000-0000000-0")],
)
def test_cnic_valid_with_or_without_dashes(value, stored):
    assert validate_cnic(value) == stored


@pytest.mark.parametrize(
    "value",
    ["35202-12345671", "352021234567-1", "352021234567", "3520-1234567-1", "35202-123456-1", "35202-1234567-12",
     "35202-1234567-1\n", "", None],
)
def test_cnic_invalid(value):
    with pytest.raises(ValidationError):
        validate_cnic(value)


def test_ntn():
    assert validate_ntn("1234567-8") == "1234567-8"
    for bad in ("1234567", "123456-8", "1234567-89", "Not Applicable"):
        with pytest.raises(ValidationError):
            validate_ntn(bad)


@pytest.mark.parametrize("value", ["03001234567", "0300-1234567", "+923001234567", "923001234567", "0300 1234567"])
def test_mobile_stored_without_dash(value):
    assert validate_mobile(value) == "03001234567"


@pytest.mark.parametrize("value", ["0400-1234567", "0300-123456", "030012345678", "+9203001234567", "", None])
def test_mobile_invalid(value):
    with pytest.raises(ValidationError):
        validate_mobile(value)


@pytest.mark.parametrize("value", ["23", "37", "31.418100", "31.41817110"])
def test_latitude_bounds_inclusive(value):
    assert validate_latitude(value) == Decimal(value)


@pytest.mark.parametrize("value", ["22.999999", "37.000001", "-31", "abc"])
def test_latitude_out_of_range(value):
    with pytest.raises(ValidationError):
        validate_latitude(value)


def test_longitude():
    assert validate_longitude(Decimal("60")) == 60 and validate_longitude("78") == 78
    for bad in ("59.999999", "78.1", "x"):
        with pytest.raises(ValidationError):
            validate_longitude(bad)


@pytest.mark.parametrize(
    "value", ["aa:bb:cc:dd:ee:ff", "AA-BB-CC-DD-EE-FF", "aabb.ccdd.eeff", "AABBCCDDEEFF", " aa bb cc dd ee ff "]
)
def test_mac_normalised(value):
    assert normalize_mac(value) == "AA:BB:CC:DD:EE:FF"


def test_mac_empty_and_invalid():
    assert normalize_mac("") == ""
    for bad in ("AA:BB:CC:DD:EE", "GG:BB:CC:DD:EE:FF", "AA:BB:CC:DD:EE:FF:00"):
        with pytest.raises(ValidationError):
            normalize_mac(bad)


def _image(fmt):
    buf = BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, fmt)
    return buf.getvalue()


@pytest.mark.parametrize(
    "content, ext", [(lambda: _image("JPEG"), ".jpg"), (lambda: _image("PNG"), ".png"),
                     (lambda: b"%PDF-1.7\n%...", ".pdf")]
)
def test_kyc_file_type_from_content(content, ext):
    # The client's name and content type are ignored; the content decides.
    upload = SimpleUploadedFile("anything.txt", content(), content_type="text/plain")
    assert validate_kyc_file(upload) == ext


@pytest.mark.parametrize(
    "name, content",
    [("cnic.pdf", b"not really a pdf"), ("cnic.txt", b"hello"), ("cnic.gif", b"GIF89a\x01\x00\x01\x00"),
     ("cnic.jpg", b"\xff\xd8\xff\xe0 truncated jpeg")],
)
def test_kyc_file_rejects_wrong_or_fake_types(name, content):
    with pytest.raises(ValidationError):
        validate_kyc_file(SimpleUploadedFile(name, content, content_type="application/pdf"))


def test_kyc_file_too_big():
    with pytest.raises(ValidationError, match="5 MB"):
        validate_kyc_file(SimpleUploadedFile("cnic.pdf", b"%PDF-" + b"0" * (5 * 1024 * 1024)))


@pytest.mark.parametrize("text", [
    "31.559527677577364, 74.40083746190392",   # Google Maps copy
    " 31.559527677577364,74.40083746190392 ",  # no space, padding
    "31.559527677577364 74.40083746190392",    # space only
    "31.559527677577364; 74.40083746190392",
    "74.40083746190392, 31.559527677577364",   # swapped: ranges never overlap in Pakistan
])
def test_parse_coordinates_accepts_google_maps_copy(text):
    from customers.validators import parse_coordinates

    assert parse_coordinates(text) == (Decimal("31.55952768"), Decimal("74.40083746"))


@pytest.mark.parametrize("text", ["", "31.5", "abc, def", "31.5, 74.4, 10", "51.5, 0.12", "31.5 N, 74.4 E"])
def test_parse_coordinates_rejects_bad_input(text):
    from customers.validators import parse_coordinates

    with pytest.raises(ValidationError):
        parse_coordinates(text)
