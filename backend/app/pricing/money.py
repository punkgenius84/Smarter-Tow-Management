"""Decimal-safe money helpers. Floats are never accepted anywhere in pricing."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Context, Decimal, localcontext

PRICING_CONTEXT = Context(prec=28, rounding=ROUND_HALF_UP)
CENT = Decimal("0.01")


class FloatNotAllowed(TypeError):
    """Raised when a float reaches pricing code (binary floats cannot represent cents)."""


def dec(value: Decimal | int | str) -> Decimal:
    """Convert to Decimal, rejecting floats and bools explicitly."""
    if isinstance(value, bool) or isinstance(value, float):
        raise FloatNotAllowed(f"Pricing values must be Decimal, int, or str; got {value!r}.")
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"Non-finite decimal: {value!r}")
        return value
    if isinstance(value, int | str):
        result = Decimal(value)
        if not result.is_finite():
            raise ValueError(f"Non-finite decimal: {value!r}")
        return result
    raise TypeError(f"Unsupported numeric type: {type(value).__name__}")


def to_minor(amount: Decimal) -> int:
    """Round a dollar amount to whole cents (half-up) and return integer minor units."""
    with localcontext(PRICING_CONTEXT):
        return int((dec(amount) / CENT).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def minor_to_decimal(minor: int) -> Decimal:
    if isinstance(minor, bool) or not isinstance(minor, int):
        raise TypeError("Minor units must be int.")
    return Decimal(minor) * CENT


def format_usd(minor: int) -> str:
    sign = "-" if minor < 0 else ""
    return f"{sign}${abs(minor) // 100:,}.{abs(minor) % 100:02d}"
