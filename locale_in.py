from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def format_indian_number(value: int | float | Decimal) -> str:
    """Format a number using Indian lakh/crore grouping."""
    decimal = Decimal(str(value))
    sign = "-" if decimal.is_signed() else ""
    decimal = abs(decimal)
    integer, separator, fraction = format(decimal, "f").partition(".")

    if len(integer) > 3:
        prefix = integer[:-3]
        grouped_prefix = []
        while len(prefix) > 2:
            grouped_prefix.append(prefix[-2:])
            prefix = prefix[:-2]
        if prefix:
            grouped_prefix.append(prefix)
        integer = ",".join([*reversed(grouped_prefix), integer[-3:]])

    rendered = sign + integer
    if separator:
        rendered += "." + fraction
    return rendered


def format_inr(value: int | float | Decimal) -> str:
    """Format currency in rupees with Indian grouping."""
    decimal = Decimal(str(value)).quantize(Decimal("0.01"))
    whole, fraction = format(decimal, "f").split(".")
    return "₹" + format_indian_number(Decimal(whole)) + "." + fraction


def format_ist(value: datetime) -> str:
    """Format a timestamp in IST using DD/MM/YYYY."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(IST).strftime("%d/%m/%Y %H:%M:%S IST")
