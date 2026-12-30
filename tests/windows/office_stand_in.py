"""Plays Excel for the tests: a window that hands out its objects the way Excel does. The build machines have no Office.

usage: python office_stand_in.py <file that says the window is ready> <file that asks it to end>
"""
from __future__ import annotations

import ctypes
import os
import re
import sys
import time

import pythoncom
import win32con
import win32gui
from win32com.server.exception import COMException
from win32com.server.util import wrap

NATIVE = 0xFFFFFFF0


class Sheet:
    _public_methods_ = ["Evaluate"]
    _public_attrs_ = ["Name", "cells"]

    def __init__(self):
        self.Name = "明细"
        self.cells = (((1.0, "张三"), (None, True)),)  # pywin32 takes the outer tuple for a list of results

    def Evaluate(self, formula):
        if formula == "bad":
            raise COMException("不行", scode=-2146827284)
        return 42.0


class Book:
    _public_methods_ = ["SaveCopyAs"]
    _public_attrs_ = ["Name", "ActiveSheet"]

    def __init__(self):
        self.Name, self.ActiveSheet, self.refused = "报表.xlsx", wrap(Sheet()), 0

    def SaveCopyAs(self, path):
        self.refused += 1
        if self.refused < 4:
            raise COMException("busy", scode=-2147418111)  # as if a cell were being edited
        with open(path, "w", encoding="utf-8") as f:
            f.write("copy")


BOOK = wrap(Book())


class App:
    _public_methods_: list[str] = []
    _public_attrs_ = ["ActiveWorkbook"]

    def __init__(self):
        self.ActiveWorkbook = BOOK


class ExcelWindow:
    _public_methods_: list[str] = []
    _public_attrs_ = ["Application", "Parent"]
    alive = 0

    def __init__(self):
        ExcelWindow.alive += 1
        self.Application, self.Parent = wrap(App()), BOOK

    def __del__(self):
        ExcelWindow.alive -= 1


def main(ready: str, end: str) -> None:
    pythoncom.CoInitialize()
    oleacc = ctypes.WinDLL("oleacc")
    oleacc.LresultFromObject.restype, oleacc.LresultFromObject.argtypes = ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    iid = (ctypes.c_byte * 16).from_buffer_copy(bytes.fromhex("0004020000000000c000000000000046"))

    def answer(_hwnd, _msg, w, lp):
        if (lp & 0xFFFFFFFF) != NATIVE:
            return 0
        obj = wrap(ExcelWindow())
        return oleacc.LresultFromObject(iid, w, int(re.search(r"obj at 0x([0-9a-fA-F]+)", repr(obj))[1], 16))

    for name, handlers in (("XLMAIN", {}), ("EXCEL7", {win32con.WM_GETOBJECT: answer})):
        wc = win32gui.WNDCLASS()
        wc.lpszClassName, wc.lpfnWndProc = name, handlers
        win32gui.RegisterClass(wc)
    top = win32gui.CreateWindow("XLMAIN", "报表.xlsx - Excel", win32con.WS_OVERLAPPEDWINDOW, 0, 0, 300, 200, 0, 0, 0, None)
    desk = win32gui.CreateWindow("STATIC", "", win32con.WS_CHILD, 0, 0, 200, 100, top, 0, 0, None)
    win32gui.CreateWindow("EXCEL7", "", win32con.WS_CHILD, 0, 0, 200, 100, desk, 0, 0, None)
    with open(ready + ".tmp", "w") as f:
        f.write(str(top))
    os.replace(ready + ".tmp", ready)
    until = time.time() + 40
    while time.time() < until and not os.path.exists(end):
        pythoncom.PumpWaitingMessages()
        time.sleep(0.005)
    for _ in range(100):
        pythoncom.PumpWaitingMessages()
        time.sleep(0.005)
    sys.exit(min(100, ExcelWindow.alive))  # 0: everybody has let go of the objects


if __name__ == "__main__":
    main(*sys.argv[1:])
