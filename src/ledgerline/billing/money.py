"""Exact decimal arithmetic for billing figures.

Money is held as ``Decimal`` from parse to report. Floats are refused on input
except through ``str()`` conversion, so a CSV value of ``2.40`` stays exactly
2.40. Rounding policy: cents with ROUND_HALF_UP, applied only when a figure is
reported, never inside a sum. Ratios with a zero denominator are ``None``
(rendered as null or blank), never NaN, infinity or an error string.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

CENT = Decimal("0.01")
RATE_PLACES = Decimal("0.0001")
ZERO = Decimal("0")

_NUMBER_CLEAN = re.compile(r"[\s,$€£]")


class MoneyParseError(ValueError):
    """A billing amount or quantity could not be parsed exactly."""


def dec(value: Any, *, field: str = "value") -> Decimal:
    """Parse ``value`` to a finite Decimal. Accepts '(1,000.00)' accounting negatives."""
    if isinstance(value, Decimal):
        out = value
    elif isinstance(value, bool):
        raise MoneyParseError(f"{field}: boolean is not a number")
    elif isinstance(value, int):
        out = Decimal(value)
    elif isinstance(value, float):
        out = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip()
        negative = text.startswith("(") and text.endswith(")")
        if negative:
            text = text[1:-1]
        text = _NUMBER_CLEAN.sub("", text)
        if text == "":
            raise MoneyParseError(f"{field}: empty value")
        try:
            out = Decimal(text)
        except InvalidOperation as exc:
            raise MoneyParseError(f"{field}: cannot parse {value!r}") from exc
        if negative:
            out = -out
    else:
        raise MoneyParseError(f"{field}: unsupported type {type(value).__name__}")
    if not out.is_finite():
        raise MoneyParseError(f"{field}: non-finite value {value!r}")
    return out


def opt_dec(value: Any, *, field: str = "value") -> Decimal | None:
    """Like :func:`dec` but blank or None means unknown (None), not zero."""
    if value is None or (isinstance(value, str) and value.strip() in {"", "-", "n/a", "NA", "null"}):
        return None
    return dec(value, field=field)


def usd(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def rate(value: Decimal) -> Decimal:
    return value.quantize(RATE_PLACES, rounding=ROUND_HALF_UP)


def ratio(numerator: Decimal, denominator: Decimal | None, places: Decimal = RATE_PLACES) -> Decimal | None:
    """numerator / denominator, or None when the denominator is zero or unknown."""
    if denominator is None or denominator == 0:
        return None
    return (numerator / denominator).quantize(places, rounding=ROUND_HALF_UP)


def jsonable(value: Any) -> Any:
    """Convert Decimals (recursively) to JSON numbers rounded at reporting time."""
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    return value
