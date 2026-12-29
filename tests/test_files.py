"""The file tool: only allowed folders, a list first, nothing overwritten, everything can be taken back."""
from __future__ import annotations

import os
import shutil

import pytest

from skydive_agent.skills.files import FileError, FileTool, openable


@pytest.fixture
def box(tmp_path):
    home = tmp_path / "home"
    for name in ("Downloads", "Desktop", "Documents", "Secret"):
        (home / name).mkdir(parents=True)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    where = {"下载": home / "Downloads", "桌面": home / "Desktop", "文档": home / "Documents", "图片": home / "Secret"}

    def recycle(paths):
        for p in paths:
            shutil.move(p, bin_ / p.name)

    def back(paths):
        for p in paths:
            shutil.move(bin_ / p.name, p)
        return list(paths)

    tool = FileTool(where.get, recycle=recycle, unrecycle=back, journal=tmp_path / "undo.json")
    tool.home, tool.bin, tool.where = home, bin_, where
    return tool


def fill(folder, *names):
    for i, n in enumerate(names):
        p = folder / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{n} {i}", encoding="utf-8")


def tree(folder):
    return sorted((str(p.relative_to(folder)), p.read_text(encoding="utf-8") if p.is_file() else None) for p in folder.rglob("*"))


def test_two_hundred_files_sorted_and_taken_back(box):
    down = box.where["下载"]
    fill(down, *(f"文件{i}.{ext}" for i, ext in enumerate(("pdf", "jpg", "docx", "xlsx") * 50)))
    before = tree(down)
    change = box.plan("move", {"in": "下载", "moves": [["*.pdf|*.docx", "下载/文档"], ["*.jpg", "图片"], ["*.xlsx", "表格"]]})
    assert tree(down) == before and change.title == "移动 200 项"  # planning touches nothing
    assert box.lines(change)[0] == f"新建文件夹 下载{os.sep}文档" and box.lines(change)[-1].startswith("……还有")
    assert box.apply(change).startswith("移动了 200 项")
    assert len(list((down / "文档").iterdir())) == 100 and len(list((down / "图片").iterdir())) == 50 and not list(down.glob("*.*"))
    assert "还原了 200 项" in box.undo() and tree(down) == before


@pytest.mark.parametrize("path", ["../Secret/a.txt", "下载/../../Secret", "图片/a.txt", "/etc/passwd", "//server/share/a", "下载/a:b", "下载/con", "下载/x. ", "不认识/a"])
def test_nothing_outside_the_allowed_folders(box, path):
    fill(box.where["下载"], "a.txt")
    with pytest.raises(FileError):
        box.path(path)
    with pytest.raises(FileError):
        box.plan("move", {"items": ["下载/a.txt"], "to": path})


def test_a_link_does_not_lead_outside(box):
    fill(box.where["图片"], "geheim.txt")
    (box.where["下载"] / "link").symlink_to(box.where["图片"], target_is_directory=True)
    with pytest.raises(FileError):
        box.listing("下载/link")
    with pytest.raises(FileError):
        box.plan("copy", {"items": ["下载/link/geheim.txt"], "to": "下载"})


def test_same_names_are_never_overwritten(box):
    down = box.where["下载"]
    fill(down, "a.txt", "x/a.txt", "y/a.txt")
    change = box.plan("move", {"moves": [[["下载/x/a.txt", "下载/y/a.txt"], "下载"]]})
    assert [s.dst.rsplit(os.sep, 1)[1] for s in change.steps] == ["a (2).txt", "a (3).txt"] and any("同名" in n for n in box.lines(change))
    fill(down, "a (2).txt")  # appears while the card is open
    assert "1 项没有做" in box.apply(change) and (down / "a (2).txt").read_text(encoding="utf-8") == "a (2).txt 0"


def test_a_personal_folder_as_target_means_that_folder(box):
    fill(box.where["下载"], "a.pdf")
    box.apply(box.plan("move", {"in": "下载", "moves": [["*.pdf", "文档"]]}))
    assert (box.where["文档"] / "a.pdf").is_file()


def test_copy_rename_and_new_folder(box):
    fill(box.where["桌面"], "报告.docx", "b.txt")
    box.apply(box.plan("copy", {"items": "桌面/报告.docx", "to": "文档/备份"}))
    assert (box.where["文档"] / "备份/报告.docx").is_file() and (box.where["桌面"] / "报告.docx").is_file()
    box.apply(box.plan("rename", {"in": "桌面", "names": [["报告.docx", "终稿"]]}))
    assert (box.where["桌面"] / "终稿.docx").is_file()
    box.undo()
    assert (box.where["桌面"] / "报告.docx").is_file()
    box.undo()
    assert not (box.where["文档"] / "备份").exists() and (box.bin / "报告.docx").exists()  # the copy goes to the bin, not into nothing
    box.apply(box.plan("mkdir", {"path": "桌面/新的/里面"}))
    box.undo()
    assert not (box.where["桌面"] / "新的").exists()
    for bad in ("a/b.txt", "con.txt", "x?.txt", "", ".."):
        with pytest.raises(FileError):
            box.plan("rename", {"in": "桌面", "names": [["b.txt", bad]]})


def test_deleting_means_recycling(box):
    fill(box.where["下载"], "a.tmp", "b.tmp", "c.txt")
    change = box.plan("trash", {"in": "下载", "items": ["*.tmp"]})
    assert box.lines(change) == (f"下载{os.sep}a.tmp → 回收站", f"下载{os.sep}b.tmp → 回收站")
    box.apply(change)
    assert (box.bin / "a.tmp").exists() and [p.name for p in box.where["下载"].iterdir()] == ["c.txt"]
    assert "还原了 2 项" in box.undo() and (box.where["下载"] / "a.tmp").exists()
    with pytest.raises(FileError):
        box.plan("trash", {"items": ["下载"]})
    with pytest.raises(FileError):
        box.plan("trash", {"in": "下载", "items": ["*.xyz"]})


def test_undo_survives_a_restart(box, tmp_path):
    fill(box.where["下载"], "a.txt")
    box.apply(box.plan("move", {"items": ["下载/a.txt"], "to": "文档"}))
    again = FileTool(box.where.get, journal=tmp_path / "undo.json")
    assert "还原了 1 项" in again.undo() and (box.where["下载"] / "a.txt").exists()
    with pytest.raises(FileError):
        again.undo()


def test_listing_and_searching(box):
    fill(box.where["文档"], "会议纪要 12月.docx", "合同/租房合同.pdf", "合同/购房合同.pdf", ".hidden", "~$tmp.docx")
    text = box.listing("文档")
    assert "共 2 项" in text and "会议纪要 12月.docx | " in text and "合同\\" in text and "hidden" not in text and "~$" not in text
    assert "没有符合" in box.listing("文档", "*.xls") and "1 项" in box.listing("文档", "*.docx") or "共 2 项" in box.listing("文档", "*.docx")
    assert [p.name for p in box.find("会议纪要")] == ["会议纪要 12月.docx"] and {p.name for p in box.find("合同")} >= {"合同", "租房合同.pdf", "购房合同.pdf"}
    assert [p.name for p in box.find("租房和同")] == ["租房合同.pdf"]  # written the way it sounds


def test_programs_are_not_opened_as_files(tmp_path):
    for bad in ("a.exe", "a.BAT", "a.ps1", "a.lnk", "a.js", "a.msi", "a.reg", "a.url"):
        assert not openable(tmp_path / bad)
    assert openable(tmp_path / "a.docx") and openable(tmp_path)
