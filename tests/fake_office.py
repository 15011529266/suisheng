"""Excel, Word and Outlook as far as the tools use them. Behaves like the real ones in the places that matter: numbers in text form, shifted formulas, refusals while busy."""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from skydive_agent.skills.formulas import letters, number

REF = re.compile(r"(\$?)([A-Z]{1,3})(\$?)(\d+)(?!\()")


class ComError(Exception):
    def __init__(self, code, said="", wrapped=False):
        super().__init__(code)
        self.hresult, self.excepinfo = -2147352567 if wrapped else code, (0, "Excel", said, "", 0, code)


class Box:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Sheet:
    def __init__(self, book, name, rows):
        self.book, self.Name, self.cells = book, name, {}
        self.dates = set()  # cells with a date format; a number put there shows as a date
        self.ProtectContents, self.FilterMode, self.arrays, self.table = False, False, set(), None
        self.UsedRange_ = None
        for r, row in enumerate(rows, 1):
            for c, v in enumerate(row, 1):
                if v is not None:
                    self.cells[r, c] = v
        self.Sort = Sort(self)
        self.shown = None

    @property
    def UsedRange(self):
        rs, cs = [r for r, _ in self.cells] or [1], [c for _, c in self.cells] or [1]
        return Range(self, min(rs), min(cs), max(rs) - min(rs) + 1, max(cs) - min(cs) + 1)

    def Range(self, a):
        a = a.replace("$", "")
        m = re.fullmatch(r"([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?", a)
        if m:
            c, r = number(m[1]), int(m[2])
            return Range(self, r, c, int(m[4] or r) - r + 1, number(m[3] or m[1]) - c + 1)
        m = re.fullmatch(r"([A-Z]+):([A-Z]+)", a)
        if m:
            return Range(self, 1, number(m[1]), 1048576, number(m[2]) - number(m[1]) + 1)
        raise ComError(-2146827284, "bad range")

    def ShowAllData(self):
        self.FilterMode, self.shown = False, None

    # -- calculation
    def value(self, r, c, two=False):
        v = self.cells.get((r, c))
        if isinstance(v, str):
            if v.startswith("="):
                return self.calc(v[1:])
            if v.startswith("'"):
                return v[1:]
        if two and isinstance(v, datetime):
            return float((v - datetime(1899, 12, 30)).days)
        if not two and isinstance(v, float) and (r, c) in self.dates:
            return datetime(1899, 12, 30) + timedelta(days=v)
        return float(v) if isinstance(v, int) and not isinstance(v, bool) else v

    def calc(self, f):
        if re.search(r"BROKEN|\($", f):
            raise ComError(-2146827284)
        if m := re.fullmatch(r"(SUM|COUNTA)\(([A-Z]+\d*:[A-Z]+\d*)\)", f):
            flat = [v for row in self.Range(m[2])._values() for v in row if v is not None]
            return float(sum(v for v in flat if isinstance(v, float))) if m[1] == "SUM" else float(len(flat))
        if m := re.fullmatch(r"([A-Z]+)(\d+)/0", f):
            return -2146826281
        expr = REF.sub(lambda m: repr(self.value(int(m[4]), number(m[2])) or 0.0), f)
        return float(eval(expr, {"__builtins__": {}}))  # test data only

    def Evaluate(self, f):
        self.book.app.check()
        if re.fullmatch(r"[A-Z]+\d+(:[A-Z]+\d+)?", f):
            return self.Range(f)
        if f == "UNIQUE(A2:A4)":
            return ((datetime(2026, 12, 3),), ("x",))
        return self.calc(f)


class Range:
    def __init__(self, sheet, r, c, n, m):
        self.sheet, self.Row, self.Column = sheet, r, c
        self.Rows, self.Columns = Box(Count=n), Box(Count=m)
        self.ListObject = sheet.table

    def _all(self):
        return ((self.Row + i, self.Column + k) for i in range(self.Rows.Count) for k in range(self.Columns.Count))

    def _grid(self, get):
        rows = tuple(tuple(get(self.Row + i, self.Column + k) for k in range(self.Columns.Count)) for i in range(min(self.Rows.Count, 5000)))
        return rows[0][0] if len(rows) == 1 and len(rows[0]) == 1 else rows

    def _values(self):
        v = self._grid(self.sheet.value)
        return v if isinstance(v, tuple) else ((v,),)

    @property
    def Value(self):
        self.sheet.book.app.check()
        return self._grid(self.sheet.value)

    @property
    def Value2(self):
        return self._grid(lambda r, c: self.sheet.value(r, c, True))

    @property
    def Formula(self):
        def one(r, c):
            v = self.sheet.cells.get((r, c))
            return "" if v is None else v[1:] if isinstance(v, str) and v.startswith("'") else str(self.sheet.value(r, c, True)).removesuffix(".0") if not isinstance(v, str) else v
        return self._grid(one)

    @Formula.setter
    def Formula(self, x):
        app = self.sheet.book.app
        app.check()
        app.writes += 1
        for r, c in self._all():
            v = x[r - self.Row][c - self.Column] if isinstance(x, tuple) else x
            if isinstance(v, str) and v.startswith("=") and not isinstance(x, tuple):
                v = REF.sub(lambda m, r=r, c=c: (m[1] + m[2] if m[1] else letters(number(m[2]) + c - self.Column)) + m[3] + (m[4] if m[3] else str(int(m[4]) + r - self.Row)), v)
            if isinstance(v, str) and v.startswith("="):
                self.sheet.calc(v[1:])
            elif isinstance(v, str) and re.fullmatch(r"-?\d+(\.\d+)?", v):
                v = float(v)
            elif isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", v):
                v = datetime.fromisoformat(v)
                self.sheet.dates.add((r, c))
            if v in ("", None):
                self.sheet.cells.pop((r, c), None)
            else:
                self.sheet.cells[r, c] = v

    @property
    def Formula2(self):
        return self.Formula

    @Formula2.setter
    def Formula2(self, x):
        self.sheet.book.app.log.append("Formula2")
        self.Formula = x

    @property
    def HasArray(self):
        hit = [x in self.sheet.arrays for x in self._all()]
        return True if all(hit) else None if any(hit) else False

    MergeCells = False

    @property
    def CurrentRegion(self):
        return self.sheet.UsedRange

    @property
    def Address(self):
        return f"${letters(self.Column)}${self.Row}"

    def AutoFilter(self, field, criteria, op=1):
        self.sheet.book.app.log.append(("filter", field, criteria, op))
        want = criteria if isinstance(criteria, list) else [criteria.removeprefix("=")]
        self.sheet.FilterMode = True
        self.sheet.shown = [r for r in range(self.Row, self.Row + self.Rows.Count) if r == self.Row or self.sheet.value(r, self.Column + field - 1) in want]

    def SpecialCells(self, kind):
        return Box(Areas=[Box(Rows=Box(Count=1)) for _ in self.sheet.shown])


class Sort:
    def __init__(self, sheet):
        self.sheet, self.keys = sheet, []
        self.SortFields = Box(Clear=self.keys.clear, Add=lambda key, on, order: self.keys.append((key.Column, order)))

    def SetRange(self, rng):
        self.rng = rng

    def Apply(self):
        s, g = self.sheet, self.rng
        rows = range(g.Row + (self.Header == 1), g.Row + g.Rows.Count)
        cols = range(g.Column, g.Column + g.Columns.Count)
        data = [{c: s.cells.get((r, c)) for c in cols} for r in rows]
        for col, order in reversed(self.keys):
            data.sort(key=lambda d, col=col: (isinstance(d[col], str), str(d[col]) if isinstance(d[col], (str, datetime)) else d[col] or 0), reverse=order == 2)
        for r, d in zip(rows, data, strict=True):
            for c, v in d.items():
                s.cells.pop((r, c), None)
                if v is not None:
                    s.cells[r, c] = v


class Book:
    def __init__(self, app, name, sheets):
        self.app, self.Name, self.ReadOnly, self.copies = app, name, False, []
        self.Worksheets = [Sheet(self, n, rows) for n, rows in sheets.items()]
        self.ActiveSheet = self.Worksheets[0]

    def SaveCopyAs(self, path):
        if self.app.no_copy:
            raise ComError(-2146827284, "disk full")
        with open(path, "w", encoding="utf-8") as f:
            f.write("copy")
        self.copies.append(path)


class Excel:
    def __init__(self, name="报表.xlsx", **sheets):
        self.busy, self.writes, self.log, self.no_copy, self.wait = 0, 0, [], False, None
        self.book = Book(self, name, sheets)
        self.ActiveCell = Range(self.book.ActiveSheet, 2, 1, 1, 1)

    def check(self):
        if self.wait is not None:
            self.wait.wait(5)
        if self.busy:
            self.busy -= 1
            raise ComError(-2147418111, wrapped=self.busy % 2 == 1)


class Word:
    """The text of a document and one selection."""

    def __init__(self, text, name="合同.docx", chosen=""):
        app = self
        self.text, self.log, self.undo = text.replace("\n", "\r") + "\r", [], []

        class Content:
            @property
            def Text(self): return app.text
            def InsertAfter(self, t): app.put(app.text[:-1] + t + "\r")
            Find = Box(Execute=lambda *a: app.put(app.text.replace(a[0].replace("^p", "\r").replace("^^", "^"), a[9].replace("^p", "\r").replace("^^", "^"))))

        class Selection:
            Type = 2 if chosen else 1
            Text = chosen or "x"

            @property
            def Range(self): return Spot()

        class Spot:
            def InsertAfter(self, t): app.put(t + app.text)
            Text = property(lambda self: chosen, lambda self, t: app.put(app.text.replace(chosen, t, 1)))

        self.Selection = Selection()
        self.UndoRecord = Box(StartCustomRecord=lambda n: self.log.append("start"), EndCustomRecord=lambda: self.log.append("end"))
        self.doc = Box(Name=name, Content=Content(), ReadOnly=False, ProtectionType=-1, TrackRevisions=False, Undo=lambda n: setattr(self, "text", self.undo.pop()))

    def put(self, text):
        self.undo.append(self.text)
        self.text = text


class Mail:
    def __init__(self):
        self.items = []

    def CreateItem(self, kind):
        m = Box(log=[])
        m.Save, m.Display = lambda: m.log.append("save"), lambda modal: m.log.append("show")
        self.items.append(m)
        return m
