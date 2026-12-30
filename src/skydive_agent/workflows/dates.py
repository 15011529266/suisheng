"""Dates that a routine has to write anew every time."""
from __future__ import annotations

import datetime as dt
import re

_TOKENS = ("YYYY", "YY", "MM", "DD", "M", "D")
# What a date may look like, and the pattern that writes it again. The longest one that fits wins.
_FORMS: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(rf"(?<![\d.\-/]){p}(?![\d])"), form) for p, form in (
    (r"(?P<y>\d{4})年(?P<m>\d{1,2})月(?P<d>\d{1,2})日", "YYYY年{m}月{d}日"), (r"(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})", "YYYY-{m}-{d}"),
    (r"(?P<y>\d{4})/(?P<m>\d{1,2})/(?P<d>\d{1,2})", "YYYY/{m}/{d}"), (r"(?P<y>\d{4})\.(?P<m>\d{1,2})\.(?P<d>\d{1,2})", "YYYY.{m}.{d}"),
    (r"(?P<y>20\d{2})(?P<m>\d{2})(?P<d>\d{2})", "YYYYMMDD"), (r"(?P<m>\d{1,2})月(?P<d>\d{1,2})日", "{m}月{d}日"),
    (r"(?P<y>\d{4})年(?P<m>\d{1,2})月(?!\d)", "YYYY年{m}月"), (r"(?P<y>20\d{2})-(?P<m>\d{2})(?!-)", "YYYY-MM"),
))


def write(day: dt.date, form: str) -> str:
    """`form` with the parts of the date in place of YYYY, MM, DD …"""
    parts = {"YYYY": f"{day.year:04d}", "YY": f"{day.year % 100:02d}", "MM": f"{day.month:02d}", "DD": f"{day.day:02d}", "M": str(day.month), "D": str(day.day)}
    return re.sub("|".join(_TOKENS), lambda m: parts[m.group(0)], form)


def shifted(day: dt.date, days: int = 0, months: int = 0) -> dt.date:
    if months:
        n = day.year * 12 + day.month - 1 + months
        day = dt.date(n // 12, n % 12 + 1, 1)
    return day + dt.timedelta(days=days)


def find(text: str, today: dt.date) -> list[tuple[int, int, str, int, int]]:
    """(start, end, form, days, months) of every date in `text` that is close to `today`: yesterday, today, tomorrow, this month, last month."""
    out: list[tuple[int, int, str, int, int]] = []
    for rx, form in _FORMS:
        for m in rx.finditer(text):
            if any(m.start() < e and s < m.end() for s, e, *_ in out):
                continue
            g = m.groupdict()
            year, month = int(g.get("y") or today.year), int(g["m"])
            full = _padded(g, spoken="月" in form)
            try:
                day = dt.date(year, month, int(g.get("d") or 1))
            except ValueError:
                continue
            shape = form.replace("{m}", "MM" if full else "M").replace("{d}", "DD" if full else "D")
            if g.get("d"):
                if abs(days := (day - today).days) <= 1:
                    out.append((m.start(), m.end(), shape, days, 0))
            elif (months := (year - today.year) * 12 + month - today.month) in (-1, 0):
                out.append((m.start(), m.end(), shape, 0, months))
    return sorted(out)


def _padded(g: dict[str, str | None], *, spoken: bool) -> bool:
    """Is a single digit written as 05? "10-12" does not tell; then 12月 goes without and 10-12 with the zero."""
    parts = [g[k] or "" for k in ("m", "d") if g.get(k)]
    if any(p[0] == "0" for p in parts):
        return True
    return not spoken and all(len(p) == 2 for p in parts)


NAMES = {(0, 0): "日期", (-1, 0): "昨天", (1, 0): "明天", (0, -1): "上月"}


def name_for(days: int, months: int, form: str) -> str:
    return "本月" if not months and "D" not in form else NAMES[(days, months)]


__all__ = ["find", "name_for", "shifted", "write"]
