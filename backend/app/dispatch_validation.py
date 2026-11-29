"""Pure input normalization for dispatch records: VINs, phone numbers, emails.

No I/O. The database CHECK constraints enforce the normalized *shape*; these functions
produce it and apply the checks a constraint can't express (the VIN check digit).
"""

from __future__ import annotations

import re

# North American VIN (49 CFR 565) transliteration and position weights. I, O and Q never
# appear in a VIN.
_TRANSLITERATION = {
    **{str(d): d for d in range(10)},
    **dict(zip("ABCDEFGH", range(1, 9), strict=True)),
    **dict(zip("JKLMN", range(1, 6), strict=True)),
    "P": 7,
    "R": 9,
    **dict(zip("STUVWXYZ", range(2, 10), strict=True)),
}
_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
_VIN_SHAPE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
_E164 = re.compile(r"^\+[1-9][0-9]{6,14}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# Digits plus ordinary phone punctuation; anything else is rejected, never stripped.
_PHONE_CHARS = re.compile(r"^\+?[0-9\s().\-]+$")
_EXTENSION = re.compile(r"(?i)(?:\bext(?:ension)?\b|\bx\s*\d|#)")


class InvalidValue(ValueError):
    """A value that can't be normalized (message is safe to show the user)."""


def normalize_vin(raw: str) -> str:
    vin = re.sub(r"[\s-]", "", raw).upper()
    if not _VIN_SHAPE.match(vin):
        raise InvalidValue("A VIN is 17 letters and digits, without I, O or Q.")
    return vin


def vin_check_digit(vin: str) -> str:
    """The expected position-9 check character for a 17-character VIN."""
    total = sum(_TRANSLITERATION[c] * w for c, w in zip(vin, _WEIGHTS, strict=True))
    remainder = total % 11
    return "X" if remainder == 10 else str(remainder)


def vin_check_digit_ok(vin: str) -> bool:
    """North American VINs carry a check digit; many non-North American ones don't."""
    return vin[8] == vin_check_digit(vin)


def normalize_phone(raw: str) -> str:
    """Return E.164. Bare 10-digit (or 1 + 10-digit) numbers are read as NANP (US/Canada).

    Only digits, spaces, ``( ) . -`` and a leading ``+`` are accepted. Letters are rejected
    rather than silently dropped, and extensions get their own message (not supported yet).
    """
    text = raw.strip()
    if _EXTENSION.search(text):
        raise InvalidValue("Phone extensions aren't supported yet; enter the main number only.")
    if not _PHONE_CHARS.match(text):
        raise InvalidValue(
            "A phone number can only contain digits, spaces, ( ) . - and a leading +."
        )
    digits = re.sub(r"\D", "", text)
    if text.startswith("+"):
        candidate = f"+{digits}"
    elif len(digits) == 10:
        candidate = f"+1{digits}"
    elif len(digits) == 11 and digits.startswith("1"):
        candidate = f"+{digits}"
    else:
        raise InvalidValue("Enter a 10-digit phone number or an international +number.")
    if candidate.startswith("+1"):
        national = candidate[2:]
        # NANP: 10 digits; area code and exchange can't start with 0 or 1.
        if len(national) != 10 or national[0] in "01" or national[3] in "01":
            raise InvalidValue("That isn't a valid US/Canada phone number.")
    if not _E164.match(candidate):
        raise InvalidValue("That isn't a valid phone number.")
    return candidate


def normalize_email(raw: str) -> str:
    email = raw.strip().lower()
    if len(email) > 254 or not _EMAIL.match(email):
        raise InvalidValue("That isn't a valid email address.")
    return email
