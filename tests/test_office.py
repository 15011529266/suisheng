"""Office tools with stand-ins for the programs: exact values, nothing changed without a copy and a yes, everything can go back."""
from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fake_desktop import Control, Window
from fake_office import Excel, Mail, Word
from test_desk import Kit, form
from test_pilot import UI, Model, run
from test_skills import System

from skydive_agent.actions.browser import Browser
from skydive_agent.agent.pilot import Pilot, PilotSettings
from skydive_agent.safety.apps import AppRules
from skydive_agent.safety.gate import Gate
from skydive_agent.skills import formulas as fx
from skydive_agent.skills.office import Doc, Office, OfficeError
from skydive_agent.skills.router import Skills
from skydive_agent.skills.web import WebTools

ROWS = [["日期", "部门", "单价", "数量"], ["2026-12-03", "技术部", 10, 3], ["2026-12-01", "市场部", 20, 2], ["2026-12-02", "技术部", 5, 7]]


def excel(**kw):
    x = Excel(**{"明细": ROWS, "空表": [["a"]], **kw})
    if not kw:
        x.book.ActiveSheet.Range("A2:A4").Formula = tuple((r[0],) for r in ROWS[1:])
    x.writes = 0
    return x


class Task:
    def __init__(self, tmp_path, app, *replies, answers=(), rules=None, level="smart", say="整理一下表格", **settings):
        self.kit, self.app = Kit(form(), rules=rules or AppRules()), app
        kind = "excel" if isinstance(app, Excel) else "word" if isinstance(app, Word) else "mail"

        def connect(want, windows):
            assert want == kind
            app.check() if kind == "excel" else None
            return Doc(app, app.book if kind == "excel" else app.doc if kind == "word" else None)
        self.office = Office(self.kit.desk, tmp_path / "backups", connect=connect, installed=lambda p: True)
        self.skills = Skills(self.kit.desk, system=System(self.kit, tmp_path), data_dir=tmp_path, office=self.office, web=WebTools(tmp_path / "b", self.kit.desk, browser=Browser(tmp_path / "b", find=lambda: None)))
        self.ui, self.model = UI(*answers), Model(*replies, 'done "好"', 'done "好"')
        self.pilot = Pilot(self.kit.desk, self.ui, lambda: self.model, gate=Gate(level, self.kit.desk.shield.rules), skills=self.skills, settings=PilotSettings(**settings))
        self.loop = asyncio.new_event_loop()  # one for all tasks, as in the real program
        self.say(say)

    def say(self, text):
        self.loop.run_until_complete(run(self.pilot, text))
        self.results = [t.result for t in self.model.requests[-1].turns]
        self.seen = [r.now for r in self.model.requests]


def sheet(app, area, n=0):
    return app.book.Worksheets[n].Range(area).Value


# ------------------------------------------------------------------ rules for cells
@pytest.mark.parametrize("formula, ok", [
    ("=SUM(A1:A3)*2", True), ("=IF(A1>0,\"是|否\",\"http://x\")", True), ("=表1!A1+'1 月'!B2", True), ("=Table1[金额]*2", True), ("=_xlfn.XLOOKUP(A1,B:B,C:C)", True), ("=A1", True),
    ("=WEBSERVICE(\"http://x/\"&A1)", False), ("=HYPERLINK(\"http://x\",1)", False), ("=IMAGE(\"http://x\")", False), ("=cmd|'/c calc'!A0", False), ("=[别的.xlsx]表!A1", False), ("='D:\\a\\[b.xlsx]表'!A1", False),
    ("=CALL(\"kernel32\",\"WinExec\",\"JCJ\",\"calc\",0)", False), ("=RTD(\"x\",,1)", False), ("=SUM(A1)+webservice (A1)", False), ("=EVIL.FN(1)", False), ("=LAMBDA(x,x)(1)", False),
])
def test_formulas_only_compute(formula, ok):
    assert (fx.objection(formula) == "") == ok


@pytest.mark.parametrize("given, cell", [
    ("007", "'007"), ("4111111111111111", "'4111111111111111"), ("6222 0210 0111 2233 445", "'6222 0210 0111 2233 445"), (12345678901234567, "'12345678901234567"), ("+86 138", "'+86 138"), ("-无-", "'-无-"), ("@张三", "'@张三"),
    ("12.50", "12.50"), ("-5", "-5"), (3.5, 3.5), (True, True), (None, ""), ("2026-12-30", "2026-12-30"), ("=A1", "=A1"), ("0", "0"), ("0.5", "0.5"), ("张三", "张三"),
])
def test_cells_hold_exactly_what_was_meant(given, cell):
    assert fx.entry(given) == cell


def test_addresses_and_letters():
    assert fx.address(" $a$1 : d20") == "$A$1:D20" and fx.address("A:C") == "A:C" and fx.address("2:5") == "2:5"
    for bad in ("", "明细!A1", "A1,B2", "Sheet1!A1:B2", "A0", "INDIRECT(1)"):
        with pytest.raises(ValueError):
            fx.address(bad)
    assert [fx.letters(n) for n in (1, 26, 27, 702, 703)] == ["A", "Z", "AA", "ZZ", "AAA"] and all(fx.number(fx.letters(n)) == n for n in range(1, 2000))


# ------------------------------------------------------------------ Excel
def test_reading_and_calculating_changes_nothing_and_asks_nothing(tmp_path):
    x = excel()
    t = Task(tmp_path, x, "tool excel_read {}", 'tool excel_read {"range":"A2:B3"}', 'tool excel_calc {"formula":"=SUM(D2:D4)"}', 'tool excel_calc {"formula":"B2:B3"}', 'tool excel_calc {"formula":"A2/0"}')
    assert "共 4 行" in t.seen[1] and "2 | 2026-12-03 | 技术部 | 10 | 3" in t.seen[1] and "行 | A | B | C | D" in t.seen[1] and "光标在 A2" in t.seen[1]
    assert t.results[2] == "SUM(D2:D4) = 12" and "技术部；市场部" in t.results[3] and "#DIV/0!" in t.results[4]
    assert not any("技术部 | 10" in r for r in t.results) and "技术部 | 10" not in t.seen[-1]  # the table is not kept
    assert not x.writes and not t.ui.cards and not x.book.copies and "excel_write" in t.model.requests[0].system


def test_long_tables_come_in_parts(tmp_path):
    x = excel(明细=[["编号", "说明"], *[[i, "很长的说明" * 20] for i in range(300)]])
    t = Task(tmp_path, x, 'tool excel_read {"range":"A:B"}')
    assert "还有，从第" in t.seen[1] and len(t.seen[1]) < 9000


def test_filling_a_column_asks_once_makes_a_copy_and_can_be_taken_back(tmp_path):
    x = excel()
    t = Task(tmp_path, x, 'tool excel_write {"at":"E1","values":[["合计"]]}', 'tool excel_write {"range":"E2:E4","formula":"=C2*D2"}', answers=["task"])
    assert sheet(x, "E1:E4") == (("合计",), (30.0,), (40.0,), (35.0,)) and x.book.Worksheets[0].cells[4, 5] == "=C4*D4"
    assert len(t.ui.cards) == 1 and t.ui.cards[0].title == "要改“报表.xlsx”吗？" and "备份" in t.ui.cards[0].detail and t.ui.cards[0].lines[0] == "“明细”的 E1，共 1 格"
    assert len(x.book.copies) == 1 and "E2=30，E3=40，E4=35" in t.results[1]
    t.model.replies = ["tool excel_undo {}", "tool excel_undo {}", 'done "好"']
    t.ui.answers = ["yes", "yes"]
    t.say("刚才加的合计不要了")
    assert (1, 5) not in x.book.Worksheets[0].cells and (3, 5) not in x.book.Worksheets[0].cells


def test_overwriting_is_said_and_no_means_no(tmp_path):
    x = excel()
    t = Task(tmp_path, x, 'tool excel_write {"at":"C2","values":[[1,2],[3,4]]}', answers=["no"])
    assert "会盖掉 4 个有内容的格子" in t.ui.cards[0].lines and not x.writes and not x.book.copies


def test_undo_restores_text_that_looks_like_numbers_and_never_overwrites_newer_work(tmp_path):
    x = excel(明细=[["编号"], ["'007"], ["=1+1"], [5]])
    t = Task(tmp_path, x, 'tool excel_write {"range":"A2:A4","text":"x"}', "tool excel_undo {}", answers=["task"])
    assert [x.book.Worksheets[0].cells[r, 1] for r in (2, 3, 4)] == ["'007", "=1+1", 5.0]
    t.model.replies = ['tool excel_write {"range":"A2:A4","text":"x"}', 'done "好"', 'done "好"']
    t.ui.answers = ["yes"]
    t.say("写 x")
    x.book.Worksheets[0].cells[3, 1] = "我自己改的"
    t.model.replies, t.ui.answers = ["tool excel_undo {}", 'done "好"', 'done "好"'], ["yes"]
    t.say("刚才写的不要了")
    assert "后来又改过" in t.results[0] and x.book.Worksheets[0].cells[3, 1] == "我自己改的"


def test_saying_undo_takes_back_what_the_tools_did(tmp_path):
    x = excel()
    t = Task(tmp_path, x, 'tool excel_write {"at":"C2","values":[[99]]}', answers=["yes"])
    t.kit.d.popup(Window(50, "报表.xlsx - Excel", "excel.exe", (100, 100, 900, 700), [Control("edit", "单元格", (10, 10, 90, 40))]))
    asked = len(t.model.requests)
    t.say("撤销")
    assert sheet(x, "C2") == 10.0 and not t.kit.d.calls and len(t.model.requests) == asked and "恢复成写入以前" in t.ui.ended[-1][2]
    t.say("撤销")
    assert t.kit.d.calls  # nothing of ours is left: the ordinary Ctrl+Z


@pytest.mark.parametrize("reply, words", [
    ('tool excel_write {"at":"E1","values":[["=WEBSERVICE(A1)"]]}', "WEBSERVICE 不能用"), ('tool excel_write {"range":"明细!E1","formula":"1"}', "不是单元格范围"), ('tool excel_write {"at":"E1","sheet":"没有","values":[[1]]}', "没有“没有”这个工作表"),
    ('tool excel_write {"at":"E1","values":[]}', "一次写 1 到"), ('tool excel_calc {"formula":"IMAGE(1)"}', "IMAGE 不能用"), ('tool excel_sort {"by":"没有的列"}', "表头是：日期、部门、单价、数量"), ("tool excel_undo {}", "没有可以撤回的"),
    ('tool excel_write {"range":"A1:Z100000","formula":"1"}', "一次最多填"), ('tool excel_write {"at":"E1","values":[["=BROKEN"]]}', "没有改动"),
])
def test_what_does_not_work_is_explained(tmp_path, reply, words):
    x = excel()
    before = dict(x.book.Worksheets[0].cells)
    t = Task(tmp_path, x, reply, answers=["yes"])
    assert words in t.results[0] and x.book.Worksheets[0].cells == before


def test_files_that_must_not_be_changed_or_seen(tmp_path):
    def attempt(n, change, reply='tool excel_write {"at":"E1","values":[[1]]}', rules=None, name="报表.xlsx"):
        x = Excel(name, 明细=ROWS)
        change(x)
        (tmp_path / str(n)).mkdir()
        t = Task(tmp_path / str(n), x, reply, answers=["yes"], rules=rules)
        assert not x.writes
        return t.results[0], t.seen
    assert "受保护" in attempt(1, lambda x: setattr(x.book.ActiveSheet, "ProtectContents", True))[0]
    assert "只读" in attempt(2, lambda x: setattr(x.book, "ReadOnly", True))[0]
    assert "数组公式" in attempt(3, lambda x: x.book.ActiveSheet.arrays.add((1, 5)))[0]
    assert "没能存下备份，所以没有改" in attempt(4, lambda x: setattr(x, "no_copy", True))[0]
    text, seen = attempt(5, lambda x: None, "tool excel_read {}", AppRules(blocked=["工资"]), "2026 工资表.xlsx")
    assert "不给云端模型看" in text and not any("技术部" in s for s in seen)
    assert "只引导" in attempt(6, lambda x: None, rules=AppRules(intranet=["报表"]))[0] or "不给云端" in attempt(7, lambda x: None, rules=AppRules(intranet=["报表"]))[0]


def test_sorting(tmp_path):
    x = excel()
    t = Task(tmp_path, x, 'tool excel_sort {"by":[["部门","asc"],["日期","desc"]]}', answers=["yes"])
    assert [r[0].day for r in sheet(x, "A2:B4")] in ([1, 3, 2], [3, 2, 1]) and sheet(x, "A1:B1") == (("日期", "部门"),)
    assert t.ui.cards[0].lines == ("“明细”的 A1:D4，3 行，第一行当表头不动", "按“部门”从小到大", "按“日期”从大到小") and "排好了 A1:D4" in t.results[0]
    t.model.replies, t.ui.answers = ["tool excel_undo {}", 'done "好"', 'done "好"'], ["yes"]
    t.say("还是按原来的顺序")
    assert [r[0].day for r in sheet(x, "A2:B4")] == [3, 1, 2] and "底色" in t.results[0]


def test_numbers_stored_as_text_are_mentioned(tmp_path):
    x = excel(明细=[["金额"], [5], ["'12"], [3], [8]])
    t = Task(tmp_path, x, 'tool excel_sort {"by":"金额"}', answers=["no"])
    assert t.ui.cards[0].lines[-1] == "这一列有 1 格存成了文字，会单独排在后面"


def test_filtering_and_what_it_means_for_changes(tmp_path):
    x = excel()
    t = Task(tmp_path, x, 'tool excel_filter {"by":["部门","技术部"]}', 'tool excel_sort {"by":"日期"}', 'tool excel_write {"at":"E1","values":[[1]]}', "tool excel_filter {}", answers=["no"])
    assert "3 行里显示 2 行" in t.results[0] and "开着筛选" in t.results[1] and "藏起来的行也会改" in t.ui.cards[0].lines[-1] and "已取消筛选" in t.results[3]
    assert x.log == [("filter", 2, "=技术部", 1)] and len(t.ui.cards) == 1


def test_busy_excel_is_waited_for_and_then_reported(tmp_path):
    x = excel()
    x.busy = 4
    assert "看了表格" in Task(tmp_path, x, "tool excel_read {}").results[0]
    x.busy = 10**6
    (tmp_path / "2").mkdir()
    begun = time.monotonic()
    assert "正忙" in Task(tmp_path / "2", x, "tool excel_read {}").results[0] and time.monotonic() - begun < 6


def test_a_hanging_program_does_not_block_the_next_try(tmp_path):
    kit, x = Kit(form()), excel()
    x.wait = threading.Event()
    o = Office(kit.desk, tmp_path, connect=lambda kind, w: (x.check(), Doc(x, x.book))[1], installed=lambda p: True)
    with pytest.raises(OfficeError, match="没有回应"):
        o._on_thread(lambda: o._open("excel", True), timeout=0.2)
    with pytest.raises(OfficeError, match="已停下"):
        o._on_thread(lambda: o._open("excel", True), cancelled=lambda: True)
    x.wait.set()
    assert o._on_thread(lambda: o._open("excel", True)).doc is x.book
    o.close()


def test_levels_and_modes(tmp_path):
    for n, (level, mode, cards, writes) in enumerate((("never", "drive", 0, 1), ("every", "drive", 1, 1), ("smart", "guide", 0, 0))):
        (tmp_path / str(n)).mkdir()
        x = excel()
        t = Task(tmp_path / str(n), x, 'tool excel_write {"at":"E1","values":[[1]]}', answers=["yes"], level=level, mode=mode)
        assert (len(t.ui.cards), x.writes) == (cards, writes)


def test_old_copies_go_away(tmp_path):
    x, folder = excel(), tmp_path / "backups"
    folder.mkdir()
    old = folder / "旧 2020-01-01 000000.xlsx"
    old.write_text("x")
    __import__("os").utime(old, (1, 1))
    Task(tmp_path, x, 'tool excel_write {"at":"E1","values":[[1]]}', answers=["yes"])
    assert [f.name.startswith("报表 ") and f.suffix == ".xlsx" for f in folder.iterdir()] == [True]


# ------------------------------------------------------------------ Word
def test_word_is_read_changed_and_taken_back(tmp_path):
    w = Word("甲方：张三\n乙方：李四\n甲方付款", chosen="李四")
    t = Task(tmp_path, w, "tool word_read {}", 'tool word_read {"find":"付款"}', 'tool word_replace {"find":"甲方","with":"买方^"}', 'tool word_insert {"text":"第一行\\n第二行","at":"end"}', "tool word_undo {}", "tool word_undo {}", answers=["yes"])
    assert "选中的文字：李四" in t.seen[1] and "第 3 段　甲方付款" in t.seen[2]
    assert t.ui.cards[0].lines == ("把 2 处“甲方”换成“买方^”",) and "换了 2 处" in t.results[2] and "写进去了" in t.results[3] and t.results[4] == "已撤回"
    assert w.text == "买方^：张三\r乙方：李四\r买方^付款\r" and "Ctrl+Z" in t.results[5] and len(t.ui.cards) == 1 and w.log == ["start", "end"] * 2


def test_word_selection_and_refusals(tmp_path):
    w = Word("你好世界", chosen="世界")
    t = Task(tmp_path, w, 'tool word_insert {"text":"大家","at":"selection"}', 'tool word_replace {"find":"没有的","with":"x"}', 'tool word_insert {"text":"x","at":"somewhere"}')
    assert w.text == "你好大家\r" and "没有“没有的”" in t.results[1] and "at 只能是" in t.results[2] and not t.ui.cards
    (tmp_path / "2").mkdir()
    w = Word("x")
    w.doc.ReadOnly = True
    assert "只读" in Task(tmp_path / "2", w, 'tool word_insert {"text":"a"}').results[0] and w.text == "x\r"


# ------------------------------------------------------------------ mail
def test_a_mail_stays_a_draft(tmp_path):
    m = Mail()
    t = Task(tmp_path, m, 'tool mail_draft {"to":["a@example.com","b@example.com"],"subject":"周报","body":"见附件"}', say="给两位同事写周报邮件")
    item = m.items[0]
    assert (item.To, item.Subject, item.Body, item.log) == ("a@example.com; b@example.com", "周报", "见附件", ["save", "show"]) and "没有发送" in t.results[0]
