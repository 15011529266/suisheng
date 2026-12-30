"""Updates from inside the program: look for a new version, download it, check it, start its installer.

Everything comes from the releases of one GitHub repository. `update.json` belongs to the newest one and says what there
is, how large it is and what its SHA-256 has to be. Two ways lead to each file, github.com and api.github.com, because in
some networks only one of them works. A download that breaks off goes on where it stopped.

Most versions change only SuiSheng itself, not Python or the speech model. `runtime` names those two parts: when they are
the same as here, a small package of a few MB is enough.

The request carries nothing about the user, not even the installed version.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from .version import REPO, VERSION

PAGE = f"https://github.com/{REPO}/releases/latest"
FULL, SMALL = "SuiSheng-Setup.exe", "SuiSheng-Update.exe"
NEWS = "update.json"
FIRST_LOOK_S, EVERY_S = 15.0, 6 * 3600.0
TRIES = 6  # in a row, without a single new byte
_MOST = 2 << 30
_NUMBER = re.compile(r"\d{1,4}(?:\.\d{1,4}){1,3}")


class UpdateError(Exception):
    """The text is for the user."""


class _Again(Exception):
    """This attempt went wrong, another one may not."""


@dataclass(frozen=True)
class Asset:
    name: str
    size: int
    sha256: str
    disk: int = 0  # bytes that the installation needs for a moment


@dataclass(frozen=True)
class Release:
    version: str
    runtime: str
    full: Asset
    small: Asset | None = None
    news: tuple[str, ...] = ()

    def fitting(self, runtime: str) -> Asset:
        return self.small if self.small is not None and runtime and runtime == self.runtime else self.full


@dataclass(frozen=True)
class News:
    """What the user is shown. kind: idle | looking | latest | found | loading | waiting | ready | installing | failed"""

    kind: str = "idle"
    version: str = ""
    lines: tuple[str, ...] = ()
    size: int = 0
    done: int = 0
    text: str = ""  # what went wrong
    asked: bool = False  # the user wanted to know, so the answer is shown in any case


def number(version: str) -> tuple[int, ...]:
    parts = [int(x) for x in version.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def read_news(raw: bytes) -> Release:
    """Nothing in the file is trusted before it has the expected form."""
    def asset(entry: Any, name: str) -> Asset:
        size, digest = entry["size"], entry["sha256"]
        if entry["name"] != name or type(size) is not int or not 0 < size < _MOST or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(name)
        disk = entry.get("disk", 0)
        return Asset(name, size, digest, disk if type(disk) is int and 0 <= disk < 8 * _MOST else 0)

    try:
        d = json.loads(raw)
        if not _NUMBER.fullmatch(d["version"]):
            raise ValueError("version")
        news = tuple(str(x)[:120] for x in d.get("news", ())[:6])
        return Release(d["version"], str(d.get("runtime", "")), asset(d["full"], FULL), asset(d["small"], SMALL) if d.get("small") else None, news)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise _Again(f"update.json: {exc!r}") from exc


def installed_at() -> Path | None:
    """The folder of the installed program. None when it runs from its source code."""
    root = Path(__file__).resolve().parents[3]
    return root if (root / "SuiSheng.exe").is_file() and (root / "python").is_dir() else None


class Updater:
    def __init__(self, folder: Path, *, version: str = VERSION, root: Path | None = None, site: str = f"https://github.com/{REPO}", api: str = f"https://api.github.com/repos/{REPO}",
                 transport: httpx.AsyncBaseTransport | None = None, pause_s: float = 1.5) -> None:
        self.folder, self.version, self.root = folder, version, root or installed_at()
        self._site, self._api, self._transport, self._pause = site.rstrip("/"), api.rstrip("/"), transport, pause_s
        self._way = 0  # the one that worked last

    @property
    def runtime(self) -> str:
        try:
            return (self.root / "runtime.txt").read_text("ascii").strip() if self.root else ""
        except (OSError, ValueError):
            return ""

    # ------------------------------------------------------------------ the network
    def _client(self) -> httpx.AsyncClient:
        from ..llm.vision import tls

        return httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=8.0), headers={"User-Agent": "SuiSheng"}, transport=self._transport, **({} if self._transport else {"verify": tls()}))

    def _known(self, url: str) -> bool:
        """Only GitHub, and only encrypted. A redirect to anywhere else is not followed."""
        if url.startswith((self._site + "/", self._api + "/")):
            return True
        u = urlsplit(url)
        host = (u.hostname or "").lower()
        return u.scheme == "https" and u.port in (None, 443) and (host in ("github.com", "api.github.com") or host.endswith(".githubusercontent.com"))

    @asynccontextmanager
    async def _get(self, http: httpx.AsyncClient, url: str, headers: dict[str, str]) -> AsyncIterator[httpx.Response]:
        for _ in range(6):
            if not self._known(url):
                raise _Again(f"led to another place: {urlsplit(url).hostname}")
            async with http.stream("GET", url, headers=headers) as r:
                if r.status_code not in (301, 302, 303, 307, 308):
                    yield r
                    return
                url = urljoin(url, r.headers.get("location", ""))
        raise _Again("too many redirects")

    async def _small_file(self, http: httpx.AsyncClient, url: str, headers: dict[str, str], most: int = 1 << 20) -> bytes:
        async with self._get(http, url, headers) as r:
            if r.status_code != 200:
                raise _Again(f"HTTP {r.status_code}")
            data = bytearray()
            async for part in r.aiter_bytes():
                data += part
                if len(data) > most:
                    raise _Again("too large")
            return bytes(data)

    async def _where(self, http: httpx.AsyncClient, way: int, name: str, version: str = "") -> tuple[str, dict[str, str]]:
        """The address of a file of the newest release, or of the one with this version."""
        if way % 2 == 0:
            return f"{self._site}/releases/{f'download/v{version}' if version else 'latest/download'}/{name}", {}
        raw = await self._small_file(http, f"{self._api}/releases/{f'tags/v{version}' if version else 'latest'}", {"Accept": "application/vnd.github+json"})
        try:
            url = next(a["url"] for a in json.loads(raw)["assets"] if a["name"] == name)
        except (ValueError, KeyError, TypeError, StopIteration) as exc:
            raise _Again(f"{name} is not in the release") from exc
        return str(url), {"Accept": "application/octet-stream"}

    # ------------------------------------------------------------------ what the engine calls
    async def look(self) -> Release | None:
        """The newest version, or None when it is not newer than this one."""
        why = ""
        async with self._client() as http:
            for i in range(4):
                way = self._way + i
                try:
                    url, headers = await self._where(http, way, NEWS)
                    found = read_news(await self._small_file(http, url, headers))
                    self._way = way % 2
                    return found if number(found.version) > number(self.version) else None
                except (_Again, httpx.HTTPError, httpx.InvalidURL) as exc:
                    why = f"{type(exc).__name__}: {exc}"
                    print(f"[Update] {('github.com', 'api.github.com')[way % 2]}: {why[:200]}", flush=True)
                if i == 1:
                    await asyncio.sleep(self._pause)
        raise UpdateError("连不上 GitHub，查不到有没有新版。过一会儿再试")

    async def fetch(self, release: Release, progress: Callable[[int, int], None] = lambda done, size: None) -> Path:
        """Download the installer and check it. What is there already is used."""
        asset = release.fitting(self.runtime)
        target, part = self.folder / f"{asset.sha256[:16]}-{asset.name}", self.folder / f"{asset.sha256[:16]}.part"
        self.folder.mkdir(parents=True, exist_ok=True)
        for old in self.folder.iterdir():  # of other versions
            if old.name not in (target.name, part.name) and re.fullmatch(r"[0-9a-f]{16}(?:\.part|-SuiSheng-\w+\.exe)", old.name):
                old.unlink(missing_ok=True)
        if target.is_file():
            if await asyncio.to_thread(self._is, target, asset):
                progress(asset.size, asset.size)
                return target
            target.unlink()
        if (free := shutil.disk_usage(self.folder).free) < asset.size + asset.disk:
            raise UpdateError(f"磁盘空间不够，需要空出 {(asset.size + asset.disk - free) / 1e6:.0f} MB")
        way, failed = self._way, 0
        async with self._client() as http:
            while (have := part.stat().st_size if part.is_file() else 0) != asset.size:
                if have > asset.size:
                    part.unlink()
                    continue
                try:
                    await self._piece(http, *await self._where(http, way, asset.name, release.version), part, have, asset.size, progress)
                except (_Again, httpx.HTTPError, httpx.InvalidURL) as exc:
                    print(f"[Update] {('github.com', 'api.github.com')[way % 2]}: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
                now = part.stat().st_size if part.is_file() else 0
                if now == asset.size:
                    break
                failed = 0 if now > have else failed + 1
                if now <= have:
                    way += 1
                if failed >= TRIES:
                    raise UpdateError("连不上 GitHub，没有下载完。再点一次会从断开的地方接着下")
                await asyncio.sleep(self._pause)
        self._way = way % 2
        if not await asyncio.to_thread(self._is, part, asset):
            part.unlink(missing_ok=True)
            raise UpdateError("下载的文件和发布的不一样，已经删掉。请再试一次")
        os.replace(part, target)
        return target

    async def _piece(self, http: httpx.AsyncClient, url: str, headers: dict[str, str], part: Path, have: int, size: int, progress: Callable[[int, int], None]) -> None:
        async with self._get(http, url, {**headers, "Accept-Encoding": "identity", **({"Range": f"bytes={have}-"} if have else {})}) as r:
            if r.status_code == 416:
                part.unlink(missing_ok=True)
                raise _Again("HTTP 416")
            if r.status_code not in (200, 206):
                raise _Again(f"HTTP {r.status_code}")
            if have and (r.status_code == 200 or not r.headers.get("content-range", "").startswith(f"bytes {have}-")):
                if r.status_code == 206:
                    raise _Again("another range than asked for")
                have = 0  # from the beginning
            with part.open("ab" if have else "wb") as f:
                progress(have, size)
                async for data in r.aiter_bytes():
                    have += len(data)
                    if have > size:
                        break
                    f.write(data)
                    progress(have, size)
        if have > size:
            part.unlink(missing_ok=True)
            raise _Again("longer than announced")

    @staticmethod
    def _is(path: Path, asset: Asset) -> bool:
        with path.open("rb") as f:
            return path.stat().st_size == asset.size and hashlib.file_digest(f, "sha256").hexdigest() == asset.sha256

    def command(self, setup: Path) -> str:
        # NSIS wants its folder last and without quotes, even when there are spaces in it.
        return f'"{setup}" /UPDATE /D={self.root}'

    def install(self, setup: Path, release: Release) -> subprocess.Popen[bytes]:
        """Start the installer. It unpacks, asks this program to close, puts the new files in place and opens it again."""
        if self.root is None or sys.platform != "win32":
            raise UpdateError("这一份随声不是用安装包装的，不能自己更新")
        if not self._is(setup, release.fitting(self.runtime)):
            setup.unlink(missing_ok=True)
            raise UpdateError("安装包被改动过，已经删掉。请再试一次")
        try:
            return subprocess.Popen(self.command(setup), cwd=self.folder, close_fds=True)  # noqa: S603 - the checked file
        except OSError as exc:
            raise UpdateError(f"安装包没有打开：{exc.strerror or exc}。可能被杀毒软件拦住了") from exc

    def tidy(self) -> None:
        """After an update its installer is not needed any more."""
        for old in self.folder.glob("*-SuiSheng-*.exe") if self.folder.is_dir() else ():
            try:
                old.unlink()
            except OSError:
                pass  # still closing
