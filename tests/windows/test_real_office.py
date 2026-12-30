"""Joining Excel through its window, with a stand-in for Excel: does Windows hand the objects over, and does SuiSheng let go of them?"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

if sys.platform != "win32" or not os.environ.get("SUISHENG_REAL"):
    pytest.skip("only on real Windows, with SUISHENG_REAL=1", allow_module_level=True)

sys.path[:0] = [str(Path(__file__).resolve().parent)]

from real import until  # noqa: E402

from skydive_agent.safety.privacy import Shield  # noqa: E402
from skydive_agent.skills.office import Office, OfficeError  # noqa: E402


def test_a_workbook_is_reached_through_its_window_and_let_go(tmp_path):
    ready, end = tmp_path / "ready", tmp_path / "end"
    excel = subprocess.Popen([sys.executable, str(Path(__file__).with_name("office_stand_in.py")), str(ready), str(end)])
    try:
        hwnd = int(until(lambda: ready.exists() and ready.read_text(), 20))
        window = SimpleNamespace(hwnd=hwnd, exe="excel.exe")
        office = Office(SimpleNamespace(own_windows=list, api=SimpleNamespace(windows=lambda: [window]), shield=Shield()), tmp_path / "backups")
        for _ in range(3):
            def look():
                d = office._open("excel", True)
                return d.exe, d.doc.Name, d.doc.ActiveSheet.Name, d.doc.ActiveSheet.cells, d.doc.ActiveSheet.Evaluate("SUM(A:A)")
            seen = office._on_thread(look)
            assert seen == ("excel.exe", "报表.xlsx", "明细", ((1.0, "张三"), (None, True)), 42.0), seen
        copy = office._on_thread(lambda: office._copy(office._open("excel", True).doc))  # refused three times at first
        assert Path(copy).read_text() == "copy" and Path(copy).suffix == ".xlsx"
        with pytest.raises(OfficeError, match="不行"):
            office._on_thread(lambda: office._open("excel", True).doc.ActiveSheet.Evaluate("bad"))
        office.close()
        end.touch()
        assert excel.wait(15) == 0  # nothing of it is held any more, so it can close
    finally:
        excel.kill()
