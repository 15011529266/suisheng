"""File tool: list, find, move, copy, rename, new folder, recycle - only inside folders the user allowed.

Every change is worked out first as a list of single steps. The user sees that list, exactly that list
is carried out, nothing is ever overwritten, and the last changes can be taken back.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .sound import alike

MAX_ITEMS = 2000
_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?$", re.I)
_BAD_NAME = re.compile(r'[<>:"|?*\x00-\x1f]')
# Opening one of these runs a program or changes the system.
RUNNABLE = frozenset({
    ".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi", ".msp", ".msix", ".appx", ".scr", ".pif", ".cpl", ".hta", ".reg", ".inf",
    ".lnk", ".url", ".jar", ".py", ".pyw", ".sh", ".dll", ".gadget", ".application", ".appref-ms", ".msc", ".scf", ".settingcontent-ms", ".library-ms", ".iso", ".img", ".vhd", ".vhdx", ".chm",
})


class FileError(OSError):
    """The message is written for the user and the model."""


@dataclass(frozen=True)
class FileStep:
    op: str  # move | copy | mkdir | trash
    src: str
    dst: str = ""


@dataclass
class Change:
    """A checked list of steps, ready to be shown and then carried out."""

    title: str
    steps: list[FileStep]
    notes: list[str] = field(default_factory=list)
    ts: float = field(default_factory=time.time)


def _size(n: int) -> str:
    return f"{n} B" if n < 1024 else f"{n / 1024:.0f} KB" if n < 1048576 else f"{n / 1048576:.1f} MB" if n < 1073741824 else f"{n / 1073741824:.1f} GB"


def unique(path: Path, taken: Iterable[Path] = ()) -> Path:
    """A free name next to `path`: "a.pdf" -> "a (2).pdf"."""
    used = {str(p).lower() for p in taken}
    if not path.exists() and str(path).lower() not in used:
        return path
    for i in range(2, 10_000):
        p = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not p.exists() and str(p).lower() not in used:
            return p
    raise FileError(f"“{path.name}”的同名文件太多了")


class FileTool:
    def __init__(self, folders: Callable[[str], Path | None], *, allowed: Iterable[str] = ("桌面", "下载", "文档"), recycle: Callable[[list[Path]], None] | None = None,
                 unrecycle: Callable[[list[Path]], list[Path]] | None = None, journal: Path | None = None) -> None:
        self._folders, self._recycle, self._unrecycle, self._journal = folders, recycle, unrecycle, journal
        self.allowed = list(allowed)
        self._lock = threading.Lock()
        self.done: list[Change] = self._load()

    # ------------------------------------------------------------------ where
    def roots(self) -> dict[str, Path]:
        """Allowed folders: names such as 下载 or full paths."""
        out: dict[str, Path] = {}
        for entry in self.allowed:
            p = self._folders(entry) or (Path(entry) if Path(entry).is_absolute() else None)
            if p is not None and p.is_dir():
                out[entry if self._folders(entry) else p.name or str(p)] = p.resolve()
        return out

    def path(self, text: str, base: Path | None = None) -> Path:
        """Turn "下载/发票/a.pdf" or a full path into a real one, or refuse it."""
        raw = str(text or "").strip().strip("\"'“”").replace("/", "\\" if os.sep == "\\" else "/").replace("\\", os.sep)
        if not raw:
            if base is not None:
                return base
            raise FileError("没有说是哪个文件夹")
        if raw.startswith((os.sep * 2, f"{os.sep}?{os.sep}", f"{os.sep}.{os.sep}")):
            raise FileError("不支持网络路径")
        roots = self.roots()
        p = Path(raw)
        if not p.is_absolute():
            head, *rest = p.parts
            start = roots.get(head)
            if start is None and base is None:
                start = next((r for n, r in roots.items() if alike(head, n) >= 0.9), None)
            if start is not None:
                p = start.joinpath(*rest)
            elif base is not None:
                p = base / p
            elif self._folders(head):
                raise FileError(f"“{head}”不在允许的文件夹里，可以在设置里加上")
            else:
                raise FileError(f"请从这几个文件夹开始写：{'、'.join(roots)}")
        for part in p.parts[1:]:
            if part in (".", "..") or _BAD_NAME.search(part) or _RESERVED.match(part) or part != part.rstrip(". "):
                raise FileError(f"文件名“{part}”不能用")
        real = Path(os.path.realpath(p))  # follows links, so a link cannot lead outside
        if not any(real == r or r in real.parents for r in roots.values()):
            raise FileError(f"“{p}”不在允许的文件夹里（{'、'.join(roots)}），可以在设置里加上")
        return real

    def label(self, p: Path | str) -> str:
        """Short name for people: 下载\\发票\\a.pdf"""
        p = Path(p)
        for name, root in self.roots().items():
            if p == root:
                return name
            if root in p.parents:
                return str(Path(name) / p.relative_to(root))
        return str(p)

    # ------------------------------------------------------------------ looking
    def _entries(self, folder: Path) -> list[os.DirEntry[str]]:
        if not folder.is_dir():
            raise FileError(f"没有“{self.label(folder)}”这个文件夹")
        try:
            with os.scandir(folder) as it:
                return sorted((e for e in it if not self._hidden(e)), key=lambda e: (not e.is_dir(), e.name.lower()))
        except PermissionError as exc:
            raise FileError(f"没有权限打开“{self.label(folder)}”") from exc

    @staticmethod
    def _hidden(e: os.DirEntry[str]) -> bool:
        if e.name.lower() in ("desktop.ini", "thumbs.db") or e.name.startswith((".", "~$")):
            return True
        try:
            return bool(getattr(e.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x6)  # hidden or system
        except OSError:
            return True

    def listing(self, folder: str, match: str = "", *, limit: int = 200) -> str:
        base = self.path(folder)
        rows, kinds, total = [], {}, 0
        for e in self._entries(base):
            if match and not e.is_dir() and not self._hits(e.name, match):
                continue
            total += 1
            kinds[("文件夹" if e.is_dir() else Path(e.name).suffix.lower() or "无后缀")] = kinds.get("文件夹" if e.is_dir() else Path(e.name).suffix.lower() or "无后缀", 0) + 1
            if len(rows) < limit:
                st = e.stat()
                rows.append(f"{e.name}\\" if e.is_dir() else f"{e.name} | {_size(st.st_size)} | {time.strftime('%Y-%m-%d', time.localtime(st.st_mtime))}")
        if not rows:
            return f"“{self.label(base)}”里没有" + (f"符合 {match} 的文件" if match else "文件")
        head = f"“{self.label(base)}”共 {total} 项" + (f"，只列前 {limit} 项。按类型：" + "，".join(f"{k} {n}" for k, n in sorted(kinds.items(), key=lambda x: -x[1])[:12]) if total > limit else "")
        return "\n".join([head, *rows])

    def find(self, name: str, folder: str = "", *, limit: int = 12, budget_s: float = 3.0) -> list[Path]:
        """Files and folders whose name contains or resembles `name`, best and newest first."""
        want, end = re.sub(r"\s+", "", name.lower()), time.monotonic() + budget_s
        found: list[tuple[float, float, Path]] = []
        for root in [self.path(folder)] if folder else list(self.roots().values()):
            for here, dirs, files in os.walk(root):
                dirs[:] = [d for d in dirs if not d.startswith((".", "$")) and d.lower() not in ("node_modules", "appdata", "__pycache__")]
                if len(Path(here).relative_to(root).parts) >= 6:
                    dirs[:] = []
                for n in [*dirs, *files]:
                    plain = re.sub(r"\s+", "", n.lower())
                    stem = Path(plain).stem
                    score = 1.0 if want in (plain, stem) else 0.95 if want in plain else (alike(want, stem) if len(want) > 1 and abs(len(want) - len(stem)) <= 3 else 0.0)
                    if score >= 0.88:
                        p = Path(here) / n
                        try:
                            found.append((score, p.stat().st_mtime, p))
                        except OSError:
                            continue
                if time.monotonic() > end:
                    break
        found.sort(key=lambda x: (-round(x[0], 1), -x[1]))
        return list(dict.fromkeys(p for _, _, p in found))[:limit]

    @staticmethod
    def _hits(name: str, patterns: str) -> bool:
        return any(fnmatch.fnmatch(name.lower(), p.strip().lower()) for p in patterns.split("|") if p.strip())

    def _pick(self, base: Path, what: Any) -> list[Path]:
        """Names or patterns ("*.pdf|*.docx") inside a folder, or full paths."""
        out: list[Path] = []
        for item in what if isinstance(what, list) else [what]:
            text = str(item or "").strip()
            if not text:
                continue
            if "*" in text or "?" in text or "|" in text:
                out += [Path(e.path) for e in self._entries(base) if not e.is_dir() and self._hits(e.name, text)]
                continue
            p = self.path(text, base)
            if not p.exists():
                raise FileError(f"没有找到“{self.label(p)}”")
            out.append(p)
        return list(dict.fromkeys(out))

    # ------------------------------------------------------------------ planning
    def plan(self, tool: str, params: dict[str, Any]) -> Change:
        """Work out the single steps of a change without touching anything."""
        base = self.path(str(params.get("in") or "")) if params.get("in") else None
        roots = set(self.roots().values())
        steps: list[FileStep] = []
        notes: list[str] = []
        taken: list[Path] = []
        if tool in ("move", "copy"):
            for pair in _pairs(params.get("moves") or [[params.get("items") or params.get("from"), params.get("to")]]):
                target = self.path(str(pair[1] or ""), base)
                if target.exists() and not target.is_dir():
                    raise FileError(f"“{self.label(target)}”是文件，不是文件夹")
                if not target.exists() and FileStep("mkdir", str(target)) not in steps:
                    steps.append(FileStep("mkdir", str(target)))
                for src in self._pick(base or self._parent_of(pair[0]), pair[0]):
                    if src in roots or src == target or src in target.parents:
                        raise FileError(f"不能把“{self.label(src)}”放进它自己里面")
                    if src.parent == target and tool == "move":
                        continue
                    dst = unique(target / src.name, taken)
                    if dst.name != src.name:
                        notes.append(f"已经有同名文件，改名为“{dst.name}”")
                    taken.append(dst)
                    steps.append(FileStep(tool, str(src), str(dst)))
            title = "移动" if tool == "move" else "复制"
        elif tool == "rename":
            for old, new in _pairs(params.get("names") or [[params.get("from"), params.get("to")]]):
                src = self.path(str(old or ""), base)
                name = str(new or "").strip()
                if not src.exists():
                    raise FileError(f"没有找到“{self.label(src)}”")
                if src in roots or not name or _BAD_NAME.search(name) or "/" in name or "\\" in name or _RESERVED.match(name) or name != name.rstrip(". "):
                    raise FileError(f"不能改名为“{name}”")
                if src.is_file() and not Path(name).suffix and src.suffix:
                    name += src.suffix
                if name == src.name:
                    continue
                dst = src.with_name(name) if name.lower() == src.name.lower() else unique(src.with_name(name), taken)
                if dst.name != name:
                    notes.append(f"已经有同名文件，改名为“{dst.name}”")
                taken.append(dst)
                steps.append(FileStep("move", str(src), str(dst)))
            title = "改名"
        elif tool == "mkdir":
            p = self.path(str(params.get("path") or ""), base)
            if p.exists():
                raise FileError(f"“{self.label(p)}”已经有了")
            steps, title = [FileStep("mkdir", str(p))], "新建文件夹"
        elif tool == "trash":
            items = params.get("items") or params.get("path")
            for src in self._pick(base or self._parent_of(items), items):
                if src in roots:
                    raise FileError(f"不能删除“{self.label(src)}”本身")
                steps.append(FileStep("trash", str(src)))
            title = "放进回收站"
        else:
            raise FileError(f"没有“{tool}”这个文件操作")
        real = [s for s in steps if s.op != "mkdir"] or steps
        if not real or (tool in ("move", "copy", "trash") and all(s.op == "mkdir" for s in steps)):
            raise FileError("没有符合的文件，什么都没有动")
        if len(steps) > MAX_ITEMS:
            raise FileError(f"一次最多处理 {MAX_ITEMS} 个文件")
        return Change(f"{title} {len(real)} 项", steps, list(dict.fromkeys(notes)))

    def _parent_of(self, what: Any) -> Path:
        """Folder for patterns such as "下载/*.pdf" when no base folder was given."""
        first = str((what[0] if isinstance(what, list) and what else what) or "").replace("\\", "/")
        head = first.rpartition("/")[0]
        return self.path(head) if head else next(iter(self.roots().values()))

    def lines(self, change: Change, *, limit: int = 60) -> tuple[str, ...]:
        """The change in words, for the confirmation card."""
        out = []
        for s in change.steps[:limit]:
            src, dst = Path(s.src), Path(s.dst) if s.dst else None
            if s.op == "mkdir":
                out.append(f"新建文件夹 {self.label(src)}")
            elif s.op == "trash":
                out.append(f"{self.label(src)} → 回收站")
            elif dst is not None and dst.parent == src.parent:
                out.append(f"{self.label(src)} → {dst.name}")
            else:
                assert dst is not None
                out.append(f"{'复制 ' if s.op == 'copy' else ''}{self.label(src)} → {self.label(dst.parent) if dst.name == src.name else self.label(dst)}")
        if len(change.steps) > limit:
            out.append(f"……还有 {len(change.steps) - limit} 项")
        return (*out, *change.notes)

    # ------------------------------------------------------------------ doing and undoing
    def apply(self, change: Change, *, cancelled: Callable[[], bool] = lambda: False) -> str:
        """Carry out exactly the steps of `change`. What cannot be done is left alone and reported."""
        finished, failed = [], []
        trash = [Path(s.src) for s in change.steps if s.op == "trash"]
        with self._lock:
            for s in change.steps:
                if s.op == "trash":
                    continue
                if cancelled():
                    break
                src, dst = Path(s.src), Path(s.dst)
                try:
                    if s.op == "mkdir":
                        if not src.exists():
                            made = [p for p in (src, *src.parents) if not p.exists()]
                            src.mkdir(parents=True)
                            finished += [FileStep("mkdir", str(p)) for p in reversed(made)]
                        continue
                    if dst.exists() and str(dst).lower() != str(src).lower():
                        raise FileError("那里刚刚多了一个同名文件")
                    if s.op == "copy":
                        shutil.copytree(src, dst) if src.is_dir() else shutil.copy2(src, dst)
                    elif src.drive == dst.drive:
                        os.rename(src, dst)  # never replaces an existing file on Windows
                    else:
                        shutil.move(src, dst)
                    finished.append(s)
                except (OSError, shutil.Error) as exc:
                    failed.append(f"{src.name}（{'正被别的软件打开' if isinstance(exc, PermissionError) else '找不到了' if isinstance(exc, FileNotFoundError) else exc}）")
            if trash and not cancelled():
                if self._recycle is None:
                    raise FileError("这台电脑上不能放进回收站")
                try:
                    self._recycle(trash)
                except OSError as exc:
                    failed.append(str(exc))
                finished += [FileStep("trash", str(p)) for p in trash if not p.exists()]
            if finished:
                self.done = [*self.done, Change(change.title, finished)][-20:]
                self._save()
        n = sum(s.op != "mkdir" for s in finished) or len(finished)
        text = f"{change.title.split(' ')[0]}了 {n} 项"
        if failed:
            text += f"，{len(failed)} 项没有做：" + "、".join(failed[:5])
            if not finished:
                raise FileError(text.replace(f"{change.title.split(' ')[0]}了 0 项，", ""))
        return text + ("（可以说“撤销刚才的文件操作”）" if finished else "")

    def undo(self) -> str:
        """Take the last change back, newest step first."""
        with self._lock:
            if not self.done:
                raise FileError("没有可以撤销的文件操作")
            change = self.done.pop()
            back, failed = 0, []
            trashed = [Path(s.src) for s in change.steps if s.op == "trash"]
            if trashed:
                got = self._unrecycle(trashed) if self._unrecycle else []
                back += len(got)
                failed += [p.name for p in trashed if p not in got]
            for s in reversed(change.steps):
                src, dst = Path(s.src), Path(s.dst)
                try:
                    if s.op == "move":
                        if src.exists() and str(src).lower() != str(dst).lower():
                            raise FileError("原来的位置已经有同名文件")
                        src.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(dst, src)
                        back += 1
                    elif s.op == "copy":
                        if self._recycle is not None:
                            self._recycle([dst])
                            back += 1
                    elif s.op == "mkdir" and src.is_dir() and not any(src.iterdir()):
                        src.rmdir()
                except OSError:
                    failed.append(dst.name or src.name)
            self._save()
        return f"已撤销“{change.title}”，还原了 {back} 项" + (f"，{len(failed)} 项没能还原：{'、'.join(failed[:5])}" if failed else "")

    def _load(self) -> list[Change]:
        try:
            rows = json.loads(self._journal.read_text(encoding="utf-8")) if self._journal and self._journal.is_file() else []
            return [Change(r["title"], [FileStep(*s) for s in r["steps"]], [], r["ts"]) for r in rows]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def _save(self) -> None:
        if self._journal is None:
            return
        try:
            self._journal.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._journal.with_suffix(".tmp")
            tmp.write_text(json.dumps([{"title": c.title, "ts": c.ts, "steps": [[s.op, s.src, s.dst] for s in c.steps]} for c in self.done], ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._journal)
        except OSError:
            pass


def _pairs(rows: Any) -> list[tuple[Any, Any]]:
    out = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            out.append((row.get("items") or row.get("match") or row.get("from"), row.get("to")))
        elif isinstance(row, (list, tuple)) and len(row) == 2:
            out.append((row[0], row[1]))
        else:
            raise FileError("每一项要写成 [文件, 去处]")
    if not out:
        raise FileError("没有说要动哪些文件")
    return out


def openable(path: Path) -> bool:
    return path.is_dir() or path.suffix.lower() not in RUNNABLE
