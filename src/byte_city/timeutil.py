"""Timestamp helpers: strict parsing of YYYY-MM-DDTHH:MM:SS+HH:MM and Dhaka clock hours."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

_TS_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})([+-])([0-9]{2}):([0-9]{2})"
)
_DATE_RE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")

DHAKA_OFFSET_S = 6 * 3600


def parse_ts(s: object) -> int | None:
    """Epoch seconds of a strictly formatted timestamp, or None if malformed / not a real instant."""
    if type(s) is not str:
        return None
    m = _TS_RE.fullmatch(s)
    if m is None:
        return None
    y, mo, d, h, mi, se = (int(g) for g in m.groups()[:6])
    sign = -1 if m.group(7) == "-" else 1
    oh, om = int(m.group(8)), int(m.group(9))
    if oh > 23 or om > 59:
        return None
    try:
        tz = timezone(sign * timedelta(hours=oh, minutes=om))
        dt = datetime(y, mo, d, h, mi, se, tzinfo=tz)
        return int(dt.timestamp())
    except (ValueError, OverflowError, OSError):
        return None


def is_valid_date(s: object) -> bool:
    """True for a real calendar date written YYYY-MM-DD."""
    if type(s) is not str:
        return False
    m = _DATE_RE.fullmatch(s)
    if m is None:
        return False
    try:
        date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return False
    return True


def dhaka_hour_key(epoch: int) -> int:
    """Integer identifying the Dhaka (+06:00) clock hour (date + hour) the instant falls in."""
    return (epoch + DHAKA_OFFSET_S) // 3600
