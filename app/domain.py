import re
from decimal import Decimal
from statistics import median

from .providers import N


def amount(s):
    if not re.fullmatch(r"\d{1,10}(?:\.\d{1,9})?", s):
        raise ValueError
    v = int(Decimal(s) * N)
    if v >= 2**63:
        raise ValueError
    return v


def fmt(n):
    if n is None:
        return "—"
    s = format(Decimal(n) / N, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def difference(ref, p):
    if ref and p:
        return (ref - p) * Decimal(100) / ref


def stats(values):
    data = list(map(Decimal, values))
    return (int(min(data)), str(median(data)), len(data)) if data else (None, None, 0)


def floor(offers, gid):
    return min((v for k, v in offers.items() if k != gid and v), default=None)


def detect(old, p):
    if not old:
        return "NEW_LISTING"
    if old["status"] == "INACTIVE":
        return "RELISTED"
    if p != old["price"]:
        return "PRICE_DROP" if p < old["price"] else "PRICE_INCREASE"
