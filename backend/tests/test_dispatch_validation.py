"""Pure tests for VIN / phone / email normalization (no database)."""

import pytest

from app.dispatch_validation import (
    InvalidValue,
    normalize_email,
    normalize_phone,
    normalize_vin,
    vin_check_digit,
    vin_check_digit_ok,
)


@pytest.mark.parametrize(
    "vin, digit",
    [
        ("1M8GDM9AXKP042788", "X"),  # 49 CFR 565 worked example (remainder 10)
        ("11111111111111111", "1"),
        ("1HGCM82633A004352", "3"),
    ],
)
def test_check_digit(vin: str, digit: str) -> None:
    assert vin_check_digit(vin) == digit
    assert vin_check_digit_ok(vin)


def test_check_digit_detects_single_character_error() -> None:
    assert not vin_check_digit_ok("1M8GDM9AXKP042789")
    assert not vin_check_digit_ok("1HGCM82633A004353")


@pytest.mark.parametrize("raw", ["1m8gdm9axkp042788", " 1M8G-DM9A XKP0 42788 "])
def test_vin_normalized(raw: str) -> None:
    assert normalize_vin(raw) == "1M8GDM9AXKP042788"


@pytest.mark.parametrize(
    "raw",
    [
        "1M8GDM9AXKP04278",
        "1M8GDM9AXKP0427888",
        "1M8GDM9AXKP04278I",
        "1M8GDM9AXKP04278Q",
        "1M8GDM9AXKP04278O",
        "",
    ],
)
def test_vin_shape_rejected(raw: str) -> None:
    with pytest.raises(InvalidValue):
        normalize_vin(raw)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("(352) 555-0142", "+13525550142"),
        ("352.555.0142", "+13525550142"),
        ("1-352-555-0142", "+13525550142"),
        ("+1 352 555 0142", "+13525550142"),
        ("+44 20 7946 0958", "+442079460958"),
    ],
)
def test_phone_normalized(raw: str, expected: str) -> None:
    assert normalize_phone(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "555-0142",
        "(152) 555-0142",
        "(352) 155-0142",
        "+1 352 555 014",
        "+0 123 456",
        "2-352-555-0142",
        "phone",
    ],
)
def test_phone_rejected(raw: str) -> None:
    with pytest.raises(InvalidValue):
        normalize_phone(raw)


def test_email() -> None:
    assert normalize_email("  Pat@Example.COM ") == "pat@example.com"
    for bad in ("pat", "pat@", "@example.com", "pat@example", "a b@c.d"):
        with pytest.raises(InvalidValue):
            normalize_email(bad)
