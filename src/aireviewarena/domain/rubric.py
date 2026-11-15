import re
from decimal import Decimal


def rating_number(value):
    match = re.match(r"^\s*(-?\d+(?:\.\d+)?)(?:\s*:|\s*$)", str(value))
    if not match:
        raise ValueError(f"Cannot parse official rating option: {value!r}")
    return Decimal(match[1])
