from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from customers.validators import (
    normalize_mac,
    parse_maps_link,
    validate_cnic,
    validate_latitude,
    validate_longitude,
    validate_mobile,
    validate_ntn,
)


@pytest.mark.parametrize("value", ["35202-1234567-1", "00000-0000000-0"])
def test_cnic_valid(value):
    assert validate_cnic(value) == value


@pytest.mark.parametrize(
    "value", ["3520212345671", "3520-1234567-1", "35202-123456-1", "35202-1234567-12", "35202-1234567-1\n", "", None]
)
def test_cnic_invalid(value):
    with pytest.raises(ValidationError):
        validate_cnic(value)


def test_ntn():
    assert validate_ntn("1234567-8") == "1234567-8"
    for bad in ("1234567", "123456-8", "1234567-89", "Not Applicable"):
        with pytest.raises(ValidationError):
            validate_ntn(bad)


def test_mobile():
    assert validate_mobile("0300-1234567") == "0300-1234567"
    for bad in ("03001234567", "0400-1234567", "0300-123456", "+92300-1234567"):
        with pytest.raises(ValidationError):
            validate_mobile(bad)


@pytest.mark.parametrize("value", ["23", "37", "31.418100"])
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


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://www.google.com/maps/@31.5204,74.3587,15z", ("31.520400", "74.358700")),
        ("https://maps.google.com/?q=31.5204,74.3587", ("31.520400", "74.358700")),
        ("https://www.google.com/maps/search/?api=1&query=31.5204%2C74.3587", ("31.520400", "74.358700")),
        # The place pin (!3d/!4d) wins over the viewport centre (@).
        (
            "https://www.google.com/maps/place/X/@31.4100,73.0700,17z/data=!3m1!4b1!4m6!3m5!8m2!3d31.4181711!4d73.0791073",
            ("31.418171", "73.079107"),
        ),
    ],
)
def test_maps_link(url, expected):
    assert parse_maps_link(url) == (Decimal(expected[0]), Decimal(expected[1]))


@pytest.mark.parametrize("url", ["https://maps.app.goo.gl/AbCdEf", "", "not a link"])
def test_maps_link_without_coordinates(url):
    assert parse_maps_link(url) is None
