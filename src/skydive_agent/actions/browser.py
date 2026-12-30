"""Web pages without the user's mouse and screen: a browser that only this program can reach.

The browser is a normal Chrome or Edge with its own profile, so web sites stay signed in there. It is
driven through a private pipe. No port is opened, because any program on the computer could use that to
take over the browser. Where the user prefers it, the everyday Chrome is used instead; Chrome then asks
the user about every connection.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .page_script import QUESTIONS, SCRIPT

WORLD = "suisheng"
VIEW = 6000  # characters of a page that the model gets at once
LIMIT = 120_000
QUIET_MS = 200
KEYS = {"enter": ("Enter", 13, "\r"), "tab": ("Tab", 9, ""), "esc": ("Escape", 27, ""), "escape": ("Escape", 27, ""), "space": (" ", 32, " "), "backspace": ("Backspace", 8, ""), "delete": ("Delete", 46, ""),
        "up": ("ArrowUp", 38, ""), "down": ("ArrowDown", 40, ""), "left": ("ArrowLeft", 37, ""), "right": ("ArrowRight", 39, ""), "home": ("Home", 36, ""), "end": ("End", 35, ""),
        "pageup": ("PageUp", 33, ""), "pagedown": ("PageDown", 34, "")}
_MODS = {"alt": 1, "ctrl": 2, "shift": 8}
_FLAGS = ("--no-first-run", "--no-default-browser-check", "--hide-crash-restore-bubble", "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding", "--disable-background-timer-throttling")
_WAITED_FOR = {"Document", "XHR", "Fetch", "Script"}
STEP_HELP = '步骤写成 ["fill",5,"文字"]、["click",7]、["select",8,"选项"]、["check",9,true]、["press","enter"]、["hover",3]、["scroll","down"]、["wait","要出现的文字"]、["back"]。网页弹出确认框时会先取消，要点“确定”就在那一步最后加上 "ok"，如 ["click",7,"ok"]'


class BrowserError(OSError):
    """One plain sentence for the user and the model."""


# ------------------------------------------------------------------ the connection
class Wire(Protocol):
    def send(self, text: str) -> None: ...
    def receive(self) -> str | None: ...
    def close(self) -> None: ...


class Pipe:
    """Starts the browser with a pair of pipes that nobody else can open."""

    def __init__(self, exe: str, args: Sequence[str]) -> None:
        to_read, to_write = os.pipe()
        back_read, back_write = os.pipe()
        try:
            self.proc = self._windows(exe, args, to_read, back_write) if sys.platform == "win32" else self._posix(exe, args, to_read, back_write)
        except OSError:
            os.close(to_write)
            os.close(back_read)
            raise
        finally:
            os.close(to_read)
            os.close(back_write)
        self._out, self._in = os.fdopen(to_write, "wb", 0), os.fdopen(back_read, "rb", 0)
        self._rest = b""

    @staticmethod
    def _windows(exe: str, args: Sequence[str], read: int, write: int) -> subprocess.Popen[bytes]:
        import msvcrt

        handles = [msvcrt.get_osfhandle(read), msvcrt.get_osfhandle(write)]  # type: ignore[attr-defined]
        for h in handles:
            os.set_handle_inheritable(h, True)  # type: ignore[attr-defined]
        info = subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles})  # type: ignore[attr-defined]
        return subprocess.Popen([exe, *args, "--remote-debugging-pipe", f"--remote-debugging-io-pipes={handles[0]},{handles[1]}"], startupinfo=info, close_fds=True)

    @staticmethod
    def _posix(exe: str, args: Sequence[str], read: int, write: int) -> subprocess.Popen[bytes]:
        # The browser expects the pipes as numbers 3 and 4.
        code = "import os,sys; r,w=int(sys.argv[1]),int(sys.argv[2]); r,w=os.dup(r),os.dup(w); a=os.dup(r); b=os.dup(w); os.dup2(a,3); os.dup2(b,4); os.closerange(5,64); os.execv(sys.argv[3], sys.argv[3:])"
        return subprocess.Popen([sys.executable, "-I", "-c", code, str(read), str(write), exe, *args, "--remote-debugging-pipe"], pass_fds=(read, write), stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)

    def send(self, text: str) -> None:
        self._out.write(text.encode("utf-8") + b"\0")

    def receive(self) -> str | None:
        while b"\0" not in self._rest:
            try:
                data = self._in.read(1 << 18)
            except (OSError, ValueError):
                return None
            if not data:
                return None
            self._rest += data
        line, _, self._rest = self._rest.partition(b"\0")
        return line.decode("utf-8", "replace")

    def close(self) -> None:
        """The browser ends by itself when its pipe is gone."""
        try:
            self._out.close()
        except OSError:
            pass
        try:
            self.proc.wait(4)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            with suppress(subprocess.TimeoutExpired):
                self.proc.wait(4)


class Socket:
    """The user's own Chrome, after the user has switched the connection on and said yes to it."""

    proc = None

    def __init__(self, folder: Path) -> None:
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import connect

        hint = "日常用的 Chrome 还没有打开连接：在 Chrome 地址栏输入 chrome://inspect/#remote-debugging，勾选允许，再试一次（需要 Chrome 144 以上）"
        try:
            port, path = (folder / "DevToolsActivePort").read_text("utf-8").split()[:2]
            self._ws = connect(f"ws://127.0.0.1:{int(port)}{path}", open_timeout=60, max_size=None, proxy=None, compression=None).__enter__()
        except (OSError, ValueError) as exc:
            raise BrowserError(hint) from exc
        except WebSocketException as exc:
            raise BrowserError("Chrome 没有同意连接。再试一次时，请在 Chrome 弹出的窗口里点允许") from exc

    def send(self, text: str) -> None:
        from websockets.exceptions import ConnectionClosed

        try:
            self._ws.send(text)
        except ConnectionClosed as exc:
            raise OSError("closed") from exc

    def receive(self) -> str | None:
        from websockets.exceptions import ConnectionClosed

        try:
            got = self._ws.recv()
        except (ConnectionClosed, OSError):
            return None
        return got if isinstance(got, str) else got.decode("utf-8", "replace")

    def close(self) -> None:
        self._ws.close()


def installed_browser() -> str:
    """Path of Chrome or Edge, the user's default one first."""
    if sys.platform != "win32":
        return os.environ.get("SUISHENG_BROWSER", "")
    import winreg

    def query(root: int, key: str, name: str = "") -> str:
        try:
            with winreg.OpenKey(root, key) as k:  # type: ignore[attr-defined]
                return str(winreg.QueryValueEx(k, name)[0])  # type: ignore[attr-defined]
        except OSError:
            return ""

    names = ["chrome.exe", "msedge.exe"]
    if "edge" in query(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice", "ProgId").lower():  # type: ignore[attr-defined]
        names.reverse()
    for name in names:
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):  # type: ignore[attr-defined]
            path = query(root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}").strip('"')
            if path and os.path.isfile(path):
                return path
    return ""


def everyday_chrome() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Google/Chrome/User Data"


# ------------------------------------------------------------------ what was read
@dataclass(frozen=True)
class Item:
    id: int
    kind: str
    name: str
    text: str = ""  # what is written on it, which may differ from the name that the page declares
    value: str = ""
    sends: str = ""  # "form": sends a form, "search": only looks something up
    options: tuple[str, ...] = ()
    link: str = ""

    def __str__(self) -> str:
        return f"“{self.name}”" if self.name else f"{self.kind} {self.id}"


@dataclass(frozen=True)
class Page:
    url: str = ""
    title: str = ""
    lines: tuple[str, ...] = ()
    items: dict[int, Item] = field(default_factory=dict)
    focus: int = 0
    login: bool = False
    more: bool = False  # there is more below, which some pages load only when it comes into view

    def show(self, *, find: str = "", start: int = 0) -> str:
        """The page as text for the model. `find` picks the lines around some words."""
        head = [f"【网页】{self.title or '（没有标题）'}", self.url[:300]]
        if self.login:
            head.append("（这一页要登录。没有登录过的网站，用 tool web_show {} 把窗口拿到前面，再 ask 用户登录好了没有。不要自己填密码。）")
        lines = list(self.lines)
        if find:
            wanted = [w.strip().lower() for w in find.split("|") if w.strip()]
            hits = [i for i, ln in enumerate(lines) if any(w in ln.lower() for w in wanted)]
            hits = hits or [i for i, ln in enumerate(lines) if any(all(x in ln.lower() for x in w.split()) for w in wanted)]
            if not hits:
                return "\n".join([*head, f"没有找到“{find}”"])
            keep = sorted({j for i in hits[:40] for j in range(max(0, i - 2), min(len(lines), i + 3))})
            lines = [ln for n, j in enumerate(keep) for ln in ((["…"] if n and keep[n - 1] != j - 1 else []) + [lines[j]])]
        body = "\n".join(lines)
        part = body[start:start + VIEW]
        if start:
            head.append(f"（从第 {start} 个字开始）")
        tail = [f'（后面还有 {len(body) - start - VIEW} 个字，用 tool web_read {{"from":{start + VIEW}}} 接着读，或者用 "find" 找）'] if len(body) > start + VIEW else []
        if self.more and not tail and not find:
            tail.append('（往下滚动可能会加载更多：["scroll","down"]）')
        return "\n".join([*head, part or "（这一页没有文字）", *tail])


@dataclass(frozen=True)
class Did:
    """What happened to a list of steps."""

    done: tuple[str, ...]
    trouble: str = ""
    asked: str = ""  # a question of the page that was answered with "cancel"


@dataclass(frozen=True)
class Step:
    verb: str
    id: int = 0
    text: str = ""
    on: bool = True
    answer: str = ""  # for a question that the page asks because of this step


def read_steps(raw: Any) -> list[Step]:
    """Steps as the model writes them; anything unclear is an error, not a guess."""
    if isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)) or not raw:
        raise BrowserError(STEP_HELP)
    out: list[Step] = []
    for s in raw[:20]:
        if isinstance(s, dict):
            s = [s.get("do") or s.get("verb") or s.get("action"), *[s[k] for k in ("id", "text", "value", "on") if k in s]]
        verb = str(s[0] if s else "").lower()
        rest = list(s[1:])
        if verb in ("fill", "type", "select", "check", "click", "hover"):
            number = str(rest[0] if rest else "").lstrip("@#wW")
            if not number.isdigit() or (verb in ("fill", "type", "select") and len(rest) < 2):
                raise BrowserError(f"这一步看不懂：{json.dumps(s, ensure_ascii=False)}。{STEP_HELP}")
            more = rest[1] if len(rest) > 1 else True
            if verb in ("click", "hover"):
                out.append(Step(verb, int(number), answer="" if more is True else str(more)))
            else:
                out.append(Step("fill" if verb == "type" else verb, int(number), "" if isinstance(more, bool) else str(more), more is not False and str(more).lower() not in ("false", "off", "0", "否"), str(rest[2]) if len(rest) > 2 else ""))
        elif verb in ("press", "scroll", "wait", "back"):
            out.append(Step(verb, 0, str(rest[0]).strip() if rest else {"scroll": "down", "press": "enter"}.get(verb, ""), answer=str(rest[1]) if len(rest) > 1 else ""))
        else:
            raise BrowserError(f"没有“{verb}”这种步骤。{STEP_HELP}")
    return out


class Browser:
    """One tab that belongs to this program. All methods block and belong on a worker thread."""

    def __init__(self, folder: Path, *, find: Callable[[], str] = installed_browser, args: Sequence[str] = (), everyday: Path | None = None) -> None:
        self.folder, self.find, self.args, self.everyday = folder, find, tuple(args), everyday
        self.daily = False  # use the user's own Chrome
        self.page = Page()  # what the model has seen last
        self.asked = ""  # the question that ended the last steps
        self._lock = threading.RLock()  # one operation at a time
        self._news = threading.Condition()
        self._wire: Any = None
        self._answers: dict[int, dict[str, Any]] = {}
        self._waiting: set[int] = set()
        self._n = 0
        self._target = self._session = ""
        self._shown = False  # the user was asked to look at the window
        self._world = 0
        self._busy: dict[str, float] = {}  # requests on their way
        self._loading: dict[str, float] = {}  # frames that go to another page
        self._said: list[tuple[str, str]] = []  # messages and questions of the page
        self._popups: list[str] = []
        self._cancelled: Callable[[], bool] = lambda: False

    # ================================================================== protocol
    def _read(self, wire: Any) -> None:
        while (text := wire.receive()) is not None:
            msg = json.loads(text)
            with self._news:
                if "id" in msg:
                    if msg["id"] in self._waiting:
                        self._answers[msg["id"]] = msg
                else:
                    self._event(msg.get("method", ""), msg.get("params", {}), msg.get("sessionId", ""))
                self._news.notify_all()
        self._lose(wire)

    def _lose(self, wire: Any) -> None:
        with self._news:
            if self._wire is wire:
                self._wire, self._session, self._target, self._world = None, "", "", 0
            self._news.notify_all()

    def _there(self) -> bool:
        """The browser is connected. A helper of a browser that has ended can hold its pipe open for a while, so the program itself counts."""
        wire = self._wire
        if wire is not None and wire.proc is not None and wire.proc.poll() is not None:
            self._lose(wire)
        return self._wire is not None

    def _event(self, method: str, p: dict[str, Any], session: str) -> None:
        if method == "Target.targetCreated":
            info = p["targetInfo"]
            if info["type"] == "page" and info.get("openerId") == self._target and self._target:
                self._popups.append(info["targetId"])
        elif method == "Target.targetDestroyed" and p["targetId"] == self._target:
            self._session, self._target, self._world = "", "", 0
        elif session != self._session or not session:
            return
        elif method == "Runtime.executionContextsCleared":
            self._world = 0
        elif method == "Network.requestWillBeSent" and p.get("type") in _WAITED_FOR:
            self._busy[p["requestId"]] = time.monotonic()
        elif method in ("Network.loadingFinished", "Network.loadingFailed"):
            self._busy.pop(p["requestId"], None)
        elif method in ("Page.frameRequestedNavigation", "Page.frameStartedLoading", "Page.frameStartedNavigating"):
            self._loading[p["frameId"]] = time.monotonic()
        elif method in ("Page.frameStoppedLoading", "Page.frameDetached", "Page.frameClearedScheduledNavigation"):
            self._loading.pop(p["frameId"], None)
        elif method == "Runtime.bindingCalled":
            kind, _, text = str(p.get("payload") or "").partition("|")
            self._said.append((kind, text))
        elif method == "Page.javascriptDialogOpening":  # a frame that the page script did not reach
            self._said.append((p["type"], str(p.get("message") or "")[:300]))
            self._n += 1
            self._post(self._n, "Page.handleJavaScriptDialog", {"accept": p["type"] in ("alert", "beforeunload")}, session)

    def _post(self, n: int, method: str, params: dict[str, Any], session: str) -> None:
        self._wire.send(json.dumps({"id": n, "method": method, "params": params, **({"sessionId": session} if session else {})}, ensure_ascii=False))

    def _call(self, method: str, params: dict[str, Any] | None = None, *, page: bool = True, timeout: float = 15.0) -> dict[str, Any]:
        """One command and its answer."""
        with self._news:
            if not self._there() or (page and not self._session):
                raise BrowserError("网页已经关了，用 web_open 重新打开")
            self._n += 1
            n = self._n
            self._waiting.add(n)
            try:
                self._post(n, method, params or {}, self._session if page else "")
                end = time.monotonic() + timeout
                while n not in self._answers:
                    if self._cancelled():
                        raise BrowserError("停下了")
                    if not self._there():
                        raise BrowserError("浏览器关掉了")
                    if (left := end - time.monotonic()) <= 0:
                        raise BrowserError("网页没有反应")
                    self._news.wait(min(left, 0.1))
                got = self._answers.pop(n)
            except (OSError, ValueError) as exc:
                raise exc if isinstance(exc, BrowserError) else BrowserError("浏览器关掉了") from exc
            finally:
                self._waiting.discard(n)
                self._answers.pop(n, None)
        if "error" in got:
            raise BrowserError(str(got["error"].get("message") or "浏览器没有照做"))
        return dict(got.get("result") or {})

    def _js(self, call: str, *args: Any, gesture: bool = False, timeout: float = 15.0) -> Any:
        """Call one of the functions of the page script."""
        for again in (True, False):
            if not self._world:
                tree = self._call("Page.getFrameTree")
                self._world = int(self._call("Page.createIsolatedWorld", {"frameId": tree["frameTree"]["frame"]["id"], "worldName": WORLD}).get("executionContextId") or 0)
                self._evaluate(SCRIPT + ";0", timeout=timeout)
            try:
                return self._evaluate(f"__ss.{call}({', '.join(json.dumps(a, ensure_ascii=False) for a in args)})", gesture=gesture, timeout=timeout)
            except BrowserError as exc:
                if not again or ("context" not in str(exc) and "__ss" not in str(exc)):
                    raise
                self._world = 0  # the page was replaced in between
        return None

    def _evaluate(self, text: str, *, gesture: bool = False, timeout: float = 15.0) -> Any:
        res = self._call("Runtime.evaluate", {"expression": text, "contextId": self._world, "returnByValue": True, "userGesture": gesture}, timeout=timeout)
        if "exceptionDetails" in res:
            d = res["exceptionDetails"]
            raise BrowserError(str(d.get("exception", {}).get("description") or d.get("text") or "网页出错").splitlines()[0][:200])
        return res.get("result", {}).get("value")

    # ================================================================== starting and ending
    @property
    def running(self) -> bool:
        return self._there()

    @property
    def shown(self) -> bool:
        """The user is looking at the window."""
        return self._shown

    def available(self) -> bool:
        return self.daily or bool(self.find())

    def _profile(self) -> list[str]:
        self.folder.mkdir(parents=True, exist_ok=True)
        return [f"--user-data-dir={self.folder}", *_FLAGS, *self.args]

    def _connect(self) -> None:
        if self._there():
            return
        if self.daily:
            wire: Any = Socket(self.everyday or everyday_chrome())
        else:
            exe = self.find()
            if not exe:
                raise BrowserError("没有找到 Chrome 或 Edge")
            wire = Pipe(exe, [*self._profile(), "--no-startup-window"])
        with self._news:
            self._wire, self._busy, self._loading = wire, {}, {}
        threading.Thread(target=self._read, args=(wire,), name="browser", daemon=True).start()
        try:
            self._call("Target.setDiscoverTargets", {"discover": True}, page=False, timeout=20)
        except BrowserError as exc:
            self._drop()
            if self.daily or str(exc) == "停下了":
                raise
            raise BrowserError("专用浏览器没有打开。如果它的窗口还开着，先关掉再试。用管理员身份运行随声时也不能用它") from exc

    def _drop(self) -> None:
        wire, self._wire = self._wire, None
        if wire is not None:
            wire.close()

    def _ensure_tab(self) -> None:
        self._connect()
        if self._session:
            return
        self._shown = False
        params: dict[str, Any] = {"url": "about:blank", "background": True}
        if not self.daily:
            params |= {"newWindow": True, "windowState": "minimized", "width": 1280, "height": 900}
        try:
            made = self._call("Target.createTarget", params, page=False)
        except BrowserError:
            made = self._call("Target.createTarget", {"url": "about:blank", "background": True, **({} if self.daily else {"newWindow": True})}, page=False)
            if not self.daily:
                self._target = made["targetId"]
                self._window("minimized")
        self._attach(made["targetId"])

    def _attach(self, target: str) -> None:
        got = self._call("Target.attachToTarget", {"targetId": target, "flatten": True}, page=False)
        with self._news:
            self._target, self._session, self._world, self._busy, self._loading = target, got["sessionId"], 0, {}, {}
            self._popups = []
        for method, params in (("Page.enable", {}), ("Runtime.enable", {}), ("Network.enable", {}), ("Emulation.setFocusEmulationEnabled", {"enabled": True}), ("Runtime.addBinding", {"name": "suishengSays", "executionContextName": WORLD}),
                               ("Page.addScriptToEvaluateOnNewDocument", {"source": SCRIPT, "worldName": WORLD, "runImmediately": True}), ("Page.addScriptToEvaluateOnNewDocument", {"source": QUESTIONS, "runImmediately": True})):
            self._call(method, params)
        self._watch()

    def _window(self, state: str) -> None:
        wid = self._call("Browser.getWindowForTarget", {"targetId": self._target}, page=False)["windowId"]
        self._call("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": state}}, page=False)

    def close(self) -> None:
        """Our own browser ends. In the everyday Chrome only the connection does."""
        with self._news:
            wire = self._wire
        if wire is None:
            return
        if not self.daily:
            try:
                self._cancelled = lambda: False
                self._call("Browser.close", page=False, timeout=2)
            except (BrowserError, OSError):
                pass
        wire.close()
        with self._news:
            if self._wire is wire:
                self._wire = None
                self._session = self._target = ""

    def sign_in(self, url: str = "about:blank") -> None:
        """Open the same profile as a normal browser without any remote control, for signing in to web sites."""
        with self._lock:
            exe = self.find()
            if not exe:
                raise BrowserError("没有找到 Chrome 或 Edge")
            if not self.daily:
                self.close()
            subprocess.Popen([exe, *self._profile(), "--new-window", url], stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL, close_fds=True)

    # ================================================================== what the tools do
    @contextmanager
    def _awake(self, cancelled: Callable[[], bool]) -> Iterator[None]:
        """One operation. A minimized page draws once a second, unless somebody seems to be watching it."""
        with self._lock:
            self._cancelled = cancelled
            if self._session:
                self._watch()
            try:
                yield
            finally:
                if self._session:
                    self._cancelled = lambda: False
                    try:
                        self._call("Page.stopScreencast", timeout=2)
                    except BrowserError:
                        pass

    def _watch(self) -> None:
        self._call("Page.startScreencast", {"format": "jpeg", "quality": 1, "maxWidth": 16, "maxHeight": 16, "everyNthFrame": 100_000})

    def open(self, url: str, cancelled: Callable[[], bool] = lambda: False) -> Page:
        with self._awake(cancelled):
            self._ensure_tab()
            self._popups = []
            res = self._call("Page.navigate", {"url": url}, timeout=30)
            if res.get("errorText"):
                raise BrowserError({"net::ERR_NAME_NOT_RESOLVED": "没有这个网站", "net::ERR_INTERNET_DISCONNECTED": "电脑没有联网", "net::ERR_CONNECTION_REFUSED": "网站拒绝连接", "net::ERR_CONNECTION_TIMED_OUT": "网站没有回应",
                                    "net::ERR_ABORTED": "这是一个下载，文件会存到下载文件夹"}.get(res["errorText"], f"网页打不开（{res['errorText']}）"))
            self._settle(loading=True)
            return self._look()

    def read(self, cancelled: Callable[[], bool] = lambda: False) -> Page:
        with self._awake(cancelled):
            if not self._session:
                raise BrowserError("还没有打开网页，先用 web_open")
            return self._look()

    def where(self) -> tuple[str, str]:
        """Address and title right now."""
        with self._lock:
            if not self._session:
                return "", ""
            info = self._call("Target.getTargetInfo", {"targetId": self._target}, page=False)["targetInfo"]
            return info["url"], info["title"]

    def _look(self) -> Page:
        got = self._js("read", LIMIT) or {}
        items = {int(i): Item(int(i), v["k"], v["n"], v["t"], v["v"], v["s"], tuple(v["o"]), v["h"]) for i, v in (got.get("items") or {}).items()}
        self.page = Page(got.get("url", ""), got.get("title", ""), tuple(got.get("lines") or ()), items, int(got.get("focus") or 0), bool(got.get("login")), bool(got.get("more")))
        return self.page

    def _settle(self, *, loading: bool = False, most: float = 8.0) -> None:
        """Until the page has loaded and stops changing."""
        begin = time.monotonic()
        end = begin + (20.0 if loading else most)
        while (now := time.monotonic()) < end and self._session:
            if self._cancelled():
                raise BrowserError("停下了")
            try:
                s = self._js("state", timeout=max(1.0, end - now)) or {}
            except BrowserError:
                if self._wire is None or self._cancelled():
                    raise
                s = {}
            with self._news:
                # A request that stays open is not a page that loads.
                busy = any(now - t < 5.0 for t in self._busy.values()) or any(now - t < 20.0 for t in self._loading.values())
            ready = s.get("ready") == "complete" or (s.get("ready") == "interactive" and now - begin > 5)
            waited = now - begin
            if ready and min(s.get("quiet", 0), waited * 1000) >= QUIET_MS and not busy:
                return
            if ready and waited > 3 and not busy:  # an animation or a clock
                return
            time.sleep(0.03)

    def _follow(self) -> str:
        """A link that opens a new tab: go on there."""
        url = next((t for kind, t in reversed(self._said) if kind == "open" and t.startswith(("http://", "https://"))), "")
        self._said = [x for x in self._said if x[0] != "open"]
        with self._news:
            new = self._popups[-1] if self._popups else ""
        if url:
            new = self._call("Target.createTarget", {"url": url, "background": True}, page=False)["targetId"]
        if not new:
            return ""
        self._attach(new)
        if not url and not self.daily and not self._shown:
            self._window("minimized")  # the browser came up with a tab that it opened by itself
        return "打开了新的标签页"

    def act(self, steps: Sequence[Step], known: dict[int, Item], cancelled: Callable[[], bool] = lambda: False) -> tuple[Did, Page]:
        """Carry out the steps. `known` holds the elements as the user or the gate has seen them; anything that changed since then ends it."""
        with self._awake(cancelled):
            done: list[str] = []
            trouble = ""
            self._said, self._popups = [], []
            for n, s in enumerate(steps):
                url = self.page.url
                try:
                    self._js("answer", s.answer or None)
                    text = self._step(s, known.get(s.id))
                except BrowserError as exc:
                    trouble = f"第 {n + 1} 步没有做成：{exc}"
                    if self._wire is None or not self._session:
                        raise
                    break
                done.append(text)
                last = n == len(steps) - 1
                if s.verb in ("click", "press", "back", "select", "check"):
                    self._settle()
                    if any(kind in ("confirm", "prompt") for kind, _ in self._said):
                        done.pop()
                        trouble = f"第 {n + 1} 步没有做：网页要先确认"
                        break
                    if new := self._follow():
                        done.append(new)
                        self._settle(loading=True)
                        if not last:
                            trouble = "网页换了，后面的步骤没有做"
                            break
                    elif not last and self._changed(url) and any(x.id for x in steps[n + 1:]) and not self._still_there(steps[n + 1:], known):
                        trouble = "网页换了，后面的步骤没有做"
                        break
                elif last:
                    self._settle(most=3.0)
            done += [f"网页提示：{t}" for kind, t in self._said if kind == "alert"]
            if self._target and not self._session:
                raise BrowserError("网页关掉了")
            self.asked = next((t for kind, t in self._said if kind in ("confirm", "prompt")), "")
            return Did(tuple(done), trouble, self.asked), self._look()

    def _changed(self, url: str) -> bool:
        return bool((self._js("state") or {}).get("url") != url)

    def _still_there(self, steps: Sequence[Step], known: dict[int, Item]) -> bool:
        return all(s.id == 0 or "bad" not in (self._js("aim", s.id, known[s.id].name if s.id in known else None) or {}) for s in steps[:1])

    # ------------------------------------------------------------------ single steps
    def _step(self, s: Step, item: Item | None) -> str:
        if s.verb == "back":
            history = self._call("Page.getNavigationHistory")
            at = history["currentIndex"]
            if at < 1 or history["entries"][at - 1]["url"] == "about:blank":
                raise BrowserError("没有上一页")
            self._call("Page.navigateToHistoryEntry", {"entryId": history["entries"][at - 1]["id"]})
            time.sleep(0.1)
            return "回到上一页"
        if s.verb == "press":
            self._press(s.text)
            return f"按 {s.text}"
        if s.verb == "scroll":
            self._js("roll", s.text)
            time.sleep(0.15)
            return "滚动了"
        if s.verb == "wait":
            end = time.monotonic() + 10
            while not self._js("says", s.text):
                if time.monotonic() > end:
                    raise BrowserError(f"等了 10 秒没有出现“{s.text}”")
                if self._cancelled():
                    raise BrowserError("停下了")
                time.sleep(0.1)
            return f"出现了“{s.text}”"
        if item is None:
            raise BrowserError(f"没有 [{s.id}]，先用 web_read 看一下")
        if s.verb == "check":
            if self._js("chosen", s.id) == s.on:
                return f"{item}本来就{'选中' if s.on else '没有选'}"
            self._click(s, item)
            time.sleep(0.05)
            if self._session and item.kind == "勾选" and self._js("chosen", s.id) != s.on:
                raise BrowserError(f"{item}点了，但没有变化")
            return f"{item}{'选中了' if s.on else '取消了'}"
        if s.verb == "click":
            self._click(s, item)
            return f"点了{item}"
        if s.verb == "hover":
            at = self._aim(s, item)
            if "x" in at:
                self._call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": at["x"], "y": at["y"]})
            time.sleep(0.2)
            return f"鼠标移到{item}上"
        if s.verb == "select":
            if item.kind != "下拉框" or not item.options:
                raise BrowserError(f"{item}不是下拉框，请点开再选")
            self._aim(s, item)
            if bad := self._js("choose", s.id, s.text):
                raise BrowserError(bad)
            return f"{item}选了“{s.text}”"
        return self._fill(s, item)

    def _aim(self, s: Step, item: Item) -> dict[str, float]:
        at = self._js("aim", s.id, item.name) or {}
        if at.get("bad"):
            raise BrowserError(f"{item}{at['bad']}")
        return at

    def _click(self, s: Step, item: Item) -> None:
        """Not with a mouse event: the browser would come to the front and take the keyboard away from the user."""
        self._aim(s, item)
        self._js("press", s.id, gesture=True)

    def _press(self, text: str) -> None:
        *mods, key = [k.strip().lower() for k in text.split("+")] or [""]
        flags = sum(_MODS.get(m, 0) for m in mods)
        name, code, char = KEYS.get(key, (key.upper() if flags & 8 else key, ord(key.upper()) if len(key) == 1 else 0, key if not flags & 3 else ""))
        if len(key) != 1 and key not in KEYS or any(m not in _MODS for m in mods):
            raise BrowserError(f"网页里没有“{text}”这个键")
        body = {"key": name, "code": f"Key{key.upper()}" if len(key) == 1 and key.isalpha() else name if len(name) > 1 else "Space" if key == "space" else "", "windowsVirtualKeyCode": code, "modifiers": flags}
        self._call("Input.dispatchKeyEvent", {"type": "keyDown" if char else "rawKeyDown", "text": char, **({"commands": ["selectAll"]} if key == "a" and flags == 2 else {}), **body})
        self._call("Input.dispatchKeyEvent", {"type": "keyUp", **body})

    def _fill(self, s: Step, item: Item) -> str:
        if item.kind not in ("输入框", "密码框", "下拉框", "滑块"):
            raise BrowserError(f"{item}不是输入框")
        self._click(s, item) if item.kind == "下拉框" else self._aim(s, item)
        how = self._js("enter", s.id) or {}
        if not how.get("plain"):  # date, number, color: typing would depend on the format
            self._js("assign", s.id, s.text)
        elif s.text:
            self._call("Input.insertText", {"text": s.text})
        elif how.get("has"):
            self._press("delete")
        if not self._js("holds", s.id, s.text):
            time.sleep(0.05)
            if not self._js("holds", s.id, s.text):  # some pages add spaces or cut the text
                now = "" if item.kind == "密码框" else next((v.value for k, v in self._look().items.items() if k == s.id), "")
                raise BrowserError(f"{item}里现在是“{now[:60]}”，和要填的不一样" if now else f"{item}没有收下这些文字")
        return f"在{item}里填了" + ("密码" if item.kind == "密码框" else f"“{s.text[:40]}{'…' if len(s.text) > 40 else ''}”")

    # ------------------------------------------------------------------ tabs and the window
    def tabs(self) -> list[tuple[str, str, str]]:
        with self._lock:
            if not self._there():
                return []
            infos = self._call("Target.getTargets", page=False)["targetInfos"]
            return [(t["targetId"], t["title"], t["url"]) for t in infos if t["type"] == "page" and t["url"].startswith(("http", "about:"))]

    def switch(self, target: str, cancelled: Callable[[], bool] = lambda: False) -> Page:
        with self._awake(cancelled):
            if target != self._target:
                self._attach(target)
            self._settle()
            return self._look()

    def show(self) -> None:
        """Bring the window to the front, for the user to sign in or to look at something."""
        with self._lock:
            if not self._session:
                raise BrowserError("还没有打开网页")
            self._shown = True
            self._window("normal")
            self._call("Page.bringToFront")
