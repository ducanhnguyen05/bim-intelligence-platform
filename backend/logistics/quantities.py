"""Exact quantities and prices. Never floats: values are parsed into Decimal and returned as decimal strings.

- Quantities: numeric(14,3). At most 3 decimals; whole numbers for materials counted in pieces (`pcs`); no unit
  conversion anywhere.
- Prices: numeric(12,2), ex VAT, in the one configured currency (settings.LOGISTICS_CURRENCY).
"""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation

from .errors import LogisticsError

MAX_QUANTITY = Decimal("1000000000")  # well inside numeric(14,3)
MAX_PRICE = Decimal("1000000000")  # well inside numeric(12,2)


def _decimal(value, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise LogisticsError(400, "invalid_number", f"{field}: must be a number.", field=field)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise LogisticsError(400, "invalid_number", f"{field}: must be a number.", field=field)
        value = repr(value)  # the shortest text that reads back as the same float, e.g. 0.1 -> "0.1"
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str) or len(value) > 40:
        raise LogisticsError(400, "invalid_number", f"{field}: must be a number.", field=field)
    try:
        d = Decimal(value.strip())
    except InvalidOperation as exc:
        raise LogisticsError(400, "invalid_number", f"{field}: must be a number.", field=field) from exc
    if not d.is_finite():
        raise LogisticsError(400, "invalid_number", f"{field}: must be a number.", field=field)
    return d


def quantity(value, unit: str | None = None, *, field: str = "quantity", signed: bool = False) -> Decimal:
    """A quantity > 0 (or != 0 when signed), at most 3 decimals, whole for pieces."""
    d = _decimal(value, field)
    if abs(d) >= MAX_QUANTITY:  # first: quantizing a huge value would overflow the decimal context
        raise LogisticsError(400, "invalid_quantity", f"{field}: too large.", field=field)
    if d != d.quantize(Decimal("0.001")):
        raise LogisticsError(400, "invalid_quantity", f"{field}: at most 3 decimals.", field=field)
    d = d.quantize(Decimal("0.001"))
    if signed:
        if d == 0:
            raise LogisticsError(400, "invalid_quantity", f"{field}: must not be zero.", field=field)
    elif d <= 0:
        raise LogisticsError(400, "invalid_quantity", f"{field}: must be greater than zero.", field=field)
    if unit == "pcs" and d != d.to_integral_value():
        raise LogisticsError(400, "invalid_quantity", f"{field}: pieces are counted in whole numbers.", field=field)
    return d


def price(value, *, field: str = "unit_price") -> Decimal | None:
    if value is None or value == "":
        return None
    d = _decimal(value, field)
    if d < 0 or d >= MAX_PRICE:
        raise LogisticsError(400, "invalid_price", f"{field}: must be between 0 and {MAX_PRICE}.", field=field)
    if d != d.quantize(Decimal("0.01")):
        raise LogisticsError(400, "invalid_price", f"{field}: at most 2 decimals.", field=field)
    return d.quantize(Decimal("0.01"))


def text(d: Decimal | None) -> str | None:
    """A quantity as plain decimal text without trailing zeros: 20.000 -> "20", 2.500 -> "2.5"."""
    if d is None:
        return None
    if d == 0:
        return "0"
    return format(d.normalize(), "f")


def money(d: Decimal | None) -> str | None:
    return None if d is None else format(d.quantize(Decimal("0.01")), "f")
