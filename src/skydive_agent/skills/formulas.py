"""What may go into a spreadsheet cell, and how cells are written down for the model. No Excel needed here."""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

# Only functions that compute something from the workbook. Everything that reaches out (WEBSERVICE, IMAGE, HYPERLINK, RTD, CALL, …) is left out on purpose.
SAFE = frozenset(["SUM", "SUMIF", "SUMIFS", "SUMPRODUCT", "SUBTOTAL", "AGGREGATE", "PRODUCT", "QUOTIENT", "MOD", "ABS", "SIGN", "INT", "TRUNC", "ROUND", "ROUNDUP", "ROUNDDOWN", "MROUND", "CEILING", "FLOOR", "CEILING.MATH", "FLOOR.MATH", "EVEN", "ODD", "SQRT", "POWER", "EXP", "LN", "LOG", "LOG10", "PI", "RAND", "RANDBETWEEN", "GCD", "LCM", "FACT", "COMBIN", "SIN", "COS", "TAN", "ASIN", "ACOS", "ATAN", "ATAN2", "DEGREES", "RADIANS", "SUMSQ", "MMULT", "TRANSPOSE", "AVERAGE", "AVERAGEA", "AVERAGEIF", "AVERAGEIFS", "COUNT", "COUNTA", "COUNTBLANK", "COUNTIF", "COUNTIFS", "MAX", "MAXA", "MAXIFS", "MIN", "MINA", "MINIFS", "MEDIAN", "MODE", "MODE.SNGL", "LARGE", "SMALL", "RANK", "RANK.EQ", "RANK.AVG", "PERCENTILE", "PERCENTILE.INC", "PERCENTILE.EXC", "PERCENTRANK", "QUARTILE", "QUARTILE.INC", "STDEV", "STDEV.S", "STDEV.P", "STDEVP", "VAR", "VAR.S", "VAR.P", "VARP", "CORREL", "COVARIANCE.P", "COVARIANCE.S", "FORECAST", "FORECAST.LINEAR", "TREND", "GROWTH", "SLOPE", "INTERCEPT", "RSQ", "FREQUENCY", "GEOMEAN", "HARMEAN", "IF", "IFS", "IFERROR", "IFNA", "AND", "OR", "NOT", "XOR", "SWITCH", "CHOOSE", "TRUE", "FALSE", "VLOOKUP", "HLOOKUP", "LOOKUP", "XLOOKUP", "INDEX", "MATCH", "XMATCH", "OFFSET", "INDIRECT", "ADDRESS", "ROW", "ROWS", "COLUMN", "COLUMNS", "AREAS", "FILTER", "SORT", "SORTBY", "UNIQUE", "SEQUENCE", "RANDARRAY", "VSTACK", "HSTACK", "TOCOL", "TOROW", "WRAPROWS", "WRAPCOLS", "TAKE", "DROP", "CHOOSECOLS", "CHOOSEROWS", "EXPAND", "LET", "GROUPBY", "PIVOTBY", "DATE", "DATEVALUE", "DATEDIF", "DAY", "DAYS", "DAYS360", "MONTH", "YEAR", "HOUR", "MINUTE", "SECOND", "TIME", "TIMEVALUE", "TODAY", "NOW", "WEEKDAY", "WEEKNUM", "ISOWEEKNUM", "WORKDAY", "WORKDAY.INTL", "NETWORKDAYS", "NETWORKDAYS.INTL", "EDATE", "EOMONTH", "YEARFRAC", "TEXT", "VALUE", "NUMBERVALUE", "LEFT", "LEFTB", "RIGHT", "RIGHTB", "MID", "MIDB", "LEN", "LENB", "FIND", "FINDB", "SEARCH", "SEARCHB", "SUBSTITUTE", "REPLACE", "REPLACEB", "TRIM", "CLEAN", "UPPER", "LOWER", "PROPER", "CONCAT", "CONCATENATE", "TEXTJOIN", "TEXTSPLIT", "TEXTBEFORE", "TEXTAFTER", "REPT", "EXACT", "CHAR", "CODE", "UNICHAR", "UNICODE", "T", "N", "FIXED", "DOLLAR", "RMB", "NUMBERSTRING", "ASC", "WIDECHAR", "JIS", "ISBLANK", "ISNUMBER", "ISTEXT", "ISNONTEXT", "ISERROR", "ISERR", "ISNA", "ISLOGICAL", "ISREF", "ISEVEN", "ISODD", "ISFORMULA", "NA", "TYPE", "ERROR.TYPE", "PMT", "PPMT", "IPMT", "PV", "FV", "NPER", "RATE", "NPV", "IRR", "XNPV", "XIRR", "MIRR", "SLN", "DB", "DDB", "SYD", "EFFECT", "NOMINAL", "CUMIPMT", "CUMPRINC", "CONVERT", "BIN2DEC", "DEC2BIN", "HEX2DEC", "DEC2HEX", "OCT2DEC", "DEC2OCT"])
_SPILLS = re.compile(r"\b(?:FILTER|SORT|SORTBY|UNIQUE|SEQUENCE|RANDARRAY|VSTACK|HSTACK|TOCOL|TOROW|WRAPROWS|WRAPCOLS|TAKE|DROP|CHOOSECOLS|CHOOSEROWS|EXPAND|TEXTSPLIT|LET|GROUPBY|PIVOTBY|XLOOKUP)\(", re.IGNORECASE)
_CALL = re.compile(r"([^\W\d][\w.]*)\s*\(")
_ERRORS = {-2146826288: "#NULL!", -2146826281: "#DIV/0!", -2146826273: "#VALUE!", -2146826265: "#REF!", -2146826259: "#NAME?", -2146826252: "#NUM!", -2146826246: "#N/A",
           -2146826245: "#GETTING_DATA", -2146826243: "#SPILL!", -2146826238: "#CALC!"}
_PLAIN = re.compile(r"-?(?:0|[1-9]\d{0,14})(?:\.\d{1,14})?%?")
_LONG_NUMBER = re.compile(r"[-+]?\d[\d ]*")
_PARSED = re.compile(r"[\d=+\-@.%$¥￥(（'/]|(?:true|false|真|假)$", re.IGNORECASE)  # Excel may take such a text for something else
_CELL = r"\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6}"
_ADDRESS = re.compile(rf"{_CELL}(?::{_CELL})?|\$?[A-Za-z]{{1,3}}:\$?[A-Za-z]{{1,3}}|\$?[1-9]\d{{0,6}}:\$?[1-9]\d{{0,6}}")


def objection(formula: str) -> str:
    """Why this formula is not accepted, "" when it is fine."""
    s = re.sub(r'"(?:[^"]|"")*"', '""', formula)
    if any(re.search(r"[\[\]\\/|:]", name) for name in re.findall(r"'((?:[^']|'')*)'", s)):
        return "公式里引用了别的文件"
    s = re.sub(r"'(?:[^']|'')*'", "S", s)
    if "|" in s or "\\" in s or re.search(r"\[[^\]]*\][^\s,;()+*/&=<>^-]*!|https?:", s, re.IGNORECASE):
        return "公式里引用了别的文件或程序"
    strange = next((n for n in _CALL.findall(s) if n.upper().removeprefix("_XLFN.").removeprefix("_XLWS.") not in SAFE), "")
    return f"公式里的 {strange} 不能用" if strange else ""


def spills(formula: str) -> bool:
    return bool(_SPILLS.search(formula))


def address(text: Any) -> str:
    a = re.sub(r"\s+", "", str(text or "")).replace("：", ":")
    if not _ADDRESS.fullmatch(a):
        raise ValueError(f"“{a[:40]}”不是单元格范围，要写成 A1 或 A2:D20")
    return a.upper()


def entry(value: Any) -> Any:
    """What to hand to Excel so that the cell holds exactly what was meant."""
    if value is None:
        return ""
    if isinstance(value, int) and abs(value) >= 10**15:
        value = str(value)  # more digits than a cell can hold as a number
    if isinstance(value, (bool, int, float)):
        return value
    s = str(value).replace("\r\n", "\n")
    if s.startswith("=") and len(s) > 1:
        if why := objection(s):
            raise ValueError(why)
        return s
    if s[:1] in ("=", "+", "-", "@") and not _PLAIN.fullmatch(s):
        return "'" + s  # would be read as a formula
    digits = s.replace(" ", "")
    if _LONG_NUMBER.fullmatch(s) and (len(digits.lstrip("+-")) > 15 or digits.lstrip("+-").startswith("0") and len(digits) > 1):
        return "'" + s  # card numbers, ID numbers and 007 must keep every digit
    return s


def keep(formula: Any, value: Any) -> Any:
    """The entry that brings a cell back to what it was. Text that looks like a number stays text."""
    if isinstance(value, str) and isinstance(formula, str) and not (formula.startswith("=") and formula != value) and _PARSED.match(formula):
        return "'" + formula
    return "" if formula is None else formula


def grid(x: Any) -> tuple[tuple[Any, ...], ...]:
    """One cell comes back as a bare value, more of them as rows."""
    return x if isinstance(x, tuple) and (not x or isinstance(x[0], tuple)) else (x,) if isinstance(x, tuple) else ((x,),)


def show(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int) and v in _ERRORS:
        return _ERRORS[v]
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() and abs(v) < 1e15 else f"{v:.10g}"
    if hasattr(v, "year") and hasattr(v, "hour"):
        day = f"{v.year:04d}-{v.month:02d}-{v.day:02d}"
        clock = f"{v.hour:02d}:{v.minute:02d}" + (f":{v.second:02d}" if v.second else "")
        return clock if v.year <= 1900 else day if clock == "00:00" else f"{day} {clock}"
    s = re.sub(r"\s*[\r\n\v\t]+\s*", " ", str(v)).strip()
    return s if len(s) <= 120 else s[:120] + "…"


def is_error(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v in _ERRORS


def letters(n: int) -> str:
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def number(col: str) -> int:
    n = 0
    for c in col.upper():
        n = n * 26 + ord(c) - 64
    return n


def table(rows: Iterable[tuple[Any, ...]], row: int, col: int, *, limit: int = 6000) -> tuple[str, int]:
    """Rows with their numbers and column letters, and how many of them fitted."""
    lines: list[str] = []
    used, count = 0, 0
    for i, r in enumerate(rows):
        if not lines:
            lines.append("行 | " + " | ".join(letters(col + k) for k in range(len(r))))
        line = f"{row + i} | " + " | ".join(show(v) for v in r)
        used += len(line) + 1
        if used > limit and count:
            break
        lines.append(line)
        count += 1
    return "\n".join(lines), count
