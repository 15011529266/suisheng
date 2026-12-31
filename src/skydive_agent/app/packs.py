"""The larger models for hearing and speaking. They are fetched in the background, so an update stays small and everything works meanwhile.

A pack can be fetched in several ways, because in some networks only some of the places work. Every piece is pinned by its
SHA-256, a download that breaks off goes on where it stopped, and a pack appears in its folder only when it is complete.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import tarfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .weights import unsigned

TRIES = 4  # in a row, without a single new byte
READY, TRYING = "ready.txt", "trying.txt"
MOST_CRASHES = 2
_SCOPE = "https://modelscope.cn/models"
_HUBS = ("https://hf-mirror.com", "https://huggingface.co")
_K2 = "https://github.com/k2-fsa/sherpa-onnx/releases/download"


class PackError(Exception):
    """The text is for the user."""


class _Again(Exception):
    """This attempt went wrong, another one may not."""


@dataclass(frozen=True)
class Fetch:
    """How far a pack is, for the settings page."""

    kind: str = "none"  # none | waiting | loading | ready | failed | off
    done: int = 0
    size: int = 0
    text: str = ""


@dataclass(frozen=True)
class Piece:
    """One file to download. `top`: it is an archive, and what is needed from it lies in this folder."""

    name: str
    size: int
    sha256: str
    url: str
    top: str = ""


@dataclass(frozen=True)
class Pack:
    id: str
    title: str
    names: tuple[str, ...]  # what has to be there in the end
    ways: tuple[tuple[Piece, ...], ...]
    disk: int  # bytes when it is unpacked
    exact: tuple[str, ...] = ()  # models that count wrong on many processors until they are rewritten, see weights.py

    @property
    def size(self) -> int:
        return sum(p.size for p in self.ways[0])

    @property
    def mark(self) -> str:
        """Changes when another version of the files is wanted."""
        return hashlib.sha256("\n".join([*sorted(p.sha256 for way in self.ways for p in way), *self.exact]).encode()).hexdigest()[:16]


def _from(base: str, files: tuple[tuple[str, int, str], ...]) -> tuple[Piece, ...]:
    return tuple(Piece(n, size, sha, f"{base}/{n}") for n, size, sha in files)


_NANO = (
    ("embedding.int8.onnx", 155584380, "95e61cd0c9c3b9543339a4cf973c95c116815e745ccc1e0285cbd81f76d18644"),
    ("encoder_adaptor.int8.onnx", 237792748, "f36dea2e30fbc33b5db1d7a7265cc976c5e5586c77b042d5adb1ad27c72db422"),
    ("llm.int8.onnx", 600356593, "dfbf9aa3be41bccc257587f151e15c63fbe1b549f2b517f5ccd5bdce3bf4322a"),
    ("Qwen3-0.6B/merges.txt", 1671853, "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5"),
    ("Qwen3-0.6B/tokenizer.json", 11422654, "aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4"),
    ("Qwen3-0.6B/vocab.json", 2776833, "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910"),
)
_NANO_NAME = "sherpa-onnx-funasr-nano-int8-2025-12-30"
_KOKORO = (
    ("model.onnx", 325561476, "99db0bc8fd0c5033d249fe922db16768b71b4a6b26cfd93d206fbf66c76efb5f"),
    ("voices.bin", 53790720, "e64a5a581d8c2a350d848f51c3121657cd83aa07ed6109172177345874a7244c"),
    ("tokens.txt", 1111, "931ab2df2400cd65d580a22402024c2347ced8ae9ea300e545144b1aacc48e14"),
    ("lexicon-us-en.txt", 5956885, "7daaab53a181be9885b853a8582bf1838186317e5dadacbcef9c426d6fa0da14"),
    ("lexicon-zh.txt", 2122145, "b8a5355d282c26b2e6b739c79dcf9a899f92abd7af3361f4039684b384da9486"),
)
_MATCHA_LARGE = (
    ("model-steps-3.onnx", 75717082, "524286bf6cf11be74329ae1c682ac69e34d6860c2ea9fd1290319d561540b16a"),
    ("vocos-16khz-univ.onnx", 53882848, "b599142a1fb8ff03de3e84ac35ff537c619e56f4267a6fe894851a42844acf9e"),
)
_MATCHA_SMALL = (
    ("tokens.txt", 21146, "77fee8e5e5dd96b3547119e6159292c648e99e065c54c97777722e3ce710b9a4"),
    ("lexicon.txt", 1400278, "599efdcdaff4df2a123ce988c2cb90abcd59b919ef609ce36eb587d68b7ca2c0"),
)
_SOFT = _from(f"{_SCOPE}/dengcunqin/matcha_tts_zh_en_20251010/resolve/master", _MATCHA_LARGE)

PACKS: dict[str, Pack] = {p.id: p for p in (
    Pack("funasr-nano", "更准的语音识别", tuple(n for n, _, _ in _NANO), (
        (Piece("nano.tar.bz2", 750635863, "c1e1bf4b31249e7f4b1af9c0e7682efa72aed939e04274cbc969ba3cb60a0c60", f"{_SCOPE}/csukuangfj/asr-models/resolve/master/{_NANO_NAME}.tar.bz2", _NANO_NAME),),
        *(_from(f"{hub}/csukuangfj/{_NANO_NAME}/resolve/main", _NANO) for hub in _HUBS),
        (Piece("nano.tar.bz2", 841730611, "eb43d7ccc2e86b243f6a03b7df361033dda66db9523d1a92bf6aca2b50c9476b", f"{_K2}/asr-models/{_NANO_NAME}.tar.bz2", _NANO_NAME),),
    ), 1_010_000_000, exact=("llm.int8.onnx",)),
    Pack("kokoro", "更自然的声音", tuple(n for n, _, _ in _KOKORO), (
        _from(f"{_HUBS[0]}/csukuangfj/kokoro-multi-lang-v1_1/resolve/main", _KOKORO),
        (Piece("kokoro.tar.bz2", 364828737, "6875844c082121da6e448dcb1e7f22f579042589e48611907a7d4913e88bed62", f"{_K2}/tts-models/kokoro-multi-lang-v1_1.tar.bz2", "kokoro-multi-lang-v1_1"),),
        _from(f"{_HUBS[1]}/csukuangfj/kokoro-multi-lang-v1_1/resolve/main", _KOKORO),
    ), 388_000_000),
    Pack("matcha", "反应最快的声音", tuple(n for n, _, _ in (*_MATCHA_LARGE, *_MATCHA_SMALL)), (
        (*_SOFT, *_from(f"{_HUBS[0]}/csukuangfj/matcha-icefall-zh-en/resolve/main", _MATCHA_SMALL)),
        (Piece("matcha.tar.bz2", 79033838, "271b804af570400d3bcdcb53bf6e53cc9f75180ee763b9f13eb5eaf2b0d086ef", f"{_K2}/tts-models/matcha-icefall-zh-en.tar.bz2", "matcha-icefall-zh-en"),
         Piece(*_MATCHA_LARGE[1], f"{_K2}/vocoder-models/vocos-16khz-univ.onnx")),
        (*_SOFT, *_from(f"{_HUBS[1]}/csukuangfj/matcha-icefall-zh-en/resolve/main", _MATCHA_SMALL)),
    ), 133_000_000),
)}


class _Stopped(Exception):
    """The program is closing, or the user does not want this pack."""


def _go_on(stop: threading.Event) -> None:
    if stop.is_set():
        raise _Stopped


_LOADING: dict[Path, int] = {}  # what is being loaded right now, with the crashes counted before


def closing() -> None:
    """The user closes the program while a model is being loaded. That is no crash."""
    for mark, before in list(_LOADING.items()):
        try:
            mark.write_text(str(before), "ascii") if before else mark.unlink(missing_ok=True)
        except OSError:
            pass


class Packs:
    def __init__(self, folder: Path, *, packs: dict[str, Pack] | None = None, transport: httpx.AsyncBaseTransport | None = None, pause_s: float = 1.5) -> None:
        self.root, self.packs, self._transport, self._pause = folder / "models", PACKS if packs is None else packs, transport, pause_s
        self._one = asyncio.Lock()

    def ready(self, id_: str) -> Path | None:
        """The folder of a complete pack."""
        pack, here = self.packs.get(id_), self.root / id_
        try:
            return here if pack is not None and not self.broken(id_) and (here / READY).read_text("ascii").strip() == pack.mark and all((here / n).is_file() for n in pack.names) else None
        except (OSError, ValueError):
            return None

    def broken(self, id_: str) -> bool:
        """The program has died twice while it was loading this."""
        return self._crashes(id_) >= MOST_CRASHES

    def _crashes(self, id_: str) -> int:
        try:
            return int((self.root / id_ / TRYING).read_text("ascii"))
        except (OSError, ValueError):
            return 0

    @contextmanager
    def trying(self, id_: str) -> Iterator[None]:
        """Around the loading. The library ends the whole program when it does not like a file, and that must not happen at every start."""
        mark, n = self.root / id_ / TRYING, self._crashes(id_)
        try:
            mark.write_text(str(n + 1), "ascii")
        except OSError:
            pass
        _LOADING[mark] = n
        try:
            yield
        finally:
            _LOADING.pop(mark, None)
        mark.unlink(missing_ok=True)

    def remove(self, id_: str) -> None:
        for path in (self.root / id_, self._work(id_)):
            shutil.rmtree(path, ignore_errors=True)

    def _work(self, id_: str) -> Path:
        return self.root / f"{id_}.loading"

    async def get(self, id_: str, progress: Callable[[int, int], None] = lambda done, size: None) -> Path:
        """Fetch a pack unless it is there already. One at a time."""
        async with self._one:
            if (here := self.ready(id_)) is not None:
                return here
            if self.broken(id_):
                await asyncio.to_thread(self.remove, id_)
            pack, work = self.packs[id_], self._work(id_)
            work.mkdir(parents=True, exist_ok=True)
            there = sum(p.stat().st_size for p in work.iterdir() if p.is_file())
            if (short := pack.size + pack.disk + 300_000_000 - there - shutil.disk_usage(work).free) > 0:
                raise PackError(f"磁盘空间不够，还差 {short / 1e6:.0f} MB")
            for n, way in enumerate(pack.ways):
                try:
                    await self._fetch(way, work, progress)
                    await self._aside(self._put_together, pack, way, work)
                    return self.root / id_
                except _Again as exc:
                    print(f"[Packs] {id_}, way {n + 1}: {str(exc)[:200]}", flush=True)
                except (OSError, tarfile.TarError, EOFError) as exc:
                    raise PackError(f"没有存下来：{exc}") from exc
            raise PackError("没有下载完。下次会从断开的地方接着下")

    @staticmethod
    async def _aside(work: Callable[..., Any], *args: Any) -> Any:
        """On another thread, which is told to stop when this is cancelled: unpacking takes a minute, and the program has to close at once."""
        stop = threading.Event()
        job = asyncio.ensure_future(asyncio.to_thread(work, stop, *args))
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            stop.set()
            await asyncio.wait({job})  # nobody else may touch these files before
            job.exception()
            raise

    async def _fetch(self, way: tuple[Piece, ...], work: Path, progress: Callable[[int, int], None]) -> None:
        from ..llm.vision import tls

        size, done = sum(p.size for p in way), 0
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0), headers={"User-Agent": "SuiSheng"}, transport=self._transport, follow_redirects=True, max_redirects=6,
                                     **({} if self._transport else {"verify": tls()})) as http:
            for p in way:
                await self._piece(http, p, work, lambda have, before=done: progress(before + have, size))
                done += p.size
                progress(done, size)

    async def _piece(self, http: httpx.AsyncClient, p: Piece, work: Path, progress: Callable[[int], None]) -> None:
        whole, part = work / p.sha256[:20], work / f"{p.sha256[:20]}.part"
        if whole.is_file():
            return
        failed, why = 0, ""
        while (have := part.stat().st_size if part.is_file() else 0) != p.size:
            if have > p.size:
                part.unlink()
                continue
            try:
                await self._some(http, p, part, have, progress)
            except (_Again, httpx.HTTPError, httpx.InvalidURL) as exc:
                why = f"{type(exc).__name__} {exc}"
            now = part.stat().st_size if part.is_file() else 0
            failed = 0 if now > have else failed + 1
            if failed >= TRIES:
                raise _Again(f"{p.url.split('/')[2]}: {why}")
            if now != p.size:
                await asyncio.sleep(self._pause)
        if not await self._aside(self._is, part, p.sha256):
            part.unlink()
            raise _Again(f"{p.url.split('/')[2]}: {p.name} is not the file that was pinned")
        os.replace(part, whole)

    @staticmethod
    async def _some(http: httpx.AsyncClient, p: Piece, part: Path, have: int, progress: Callable[[int], None]) -> None:
        async with http.stream("GET", p.url, headers={"Accept-Encoding": "identity", **({"Range": f"bytes={have}-"} if have else {})}) as r:
            if r.url.scheme != "https" and r.url.host not in ("127.0.0.1", "localhost"):
                raise _Again("led to an address without encryption")
            if r.status_code not in (200, 206):
                raise _Again(f"HTTP {r.status_code}")
            if have and not (r.status_code == 206 and r.headers.get("content-range", "").startswith(f"bytes {have}-")):
                if r.status_code == 206:
                    raise _Again("another range than asked for")
                have = 0  # from the beginning
            with part.open("ab" if have else "wb") as f:
                async for data in r.aiter_bytes():
                    have += len(data)
                    if have > p.size:
                        break
                    f.write(data)
                    progress(have)
        if have > p.size:
            part.unlink(missing_ok=True)
            raise _Again("longer than announced")

    @staticmethod
    def _is(stop: threading.Event, path: Path, sha256: str) -> bool:
        h = hashlib.sha256()
        with path.open("rb") as f:
            while data := f.read(1 << 20):
                _go_on(stop)
                h.update(data)
        return h.hexdigest() == sha256

    def _put_together(self, stop: threading.Event, pack: Pack, way: tuple[Piece, ...], work: Path) -> None:
        """Build the folder next to its place and move it there in one step."""
        new, here = work / "new", self.root / pack.id
        shutil.rmtree(new, ignore_errors=True)
        for p in way:
            if p.top:
                self._unpack(stop, work / p.sha256[:20], p.top, pack.names, new)
        for p in way:
            if not p.top:
                (new / p.name).parent.mkdir(parents=True, exist_ok=True)
                os.replace(work / p.sha256[:20], new / p.name)
        if missing := [n for n in pack.names if not (new / n).is_file()]:
            raise _Again(f"{missing[0]} is missing")
        for name in pack.exact:
            _go_on(stop)
            try:
                unsigned(new / name)
            except (ValueError, KeyError, IndexError) as exc:
                raise _Again(f"{name} cannot be rewritten: {exc}") from exc
        (new / READY).write_text(pack.mark, "ascii")
        shutil.rmtree(here, ignore_errors=True)
        os.replace(new, here)
        shutil.rmtree(work, ignore_errors=True)

    @staticmethod
    def _unpack(stop: threading.Event, archive: Path, top: str, names: tuple[str, ...], out: Path) -> None:
        left = {f"{top}/{n}": n for n in names}
        with tarfile.open(archive, "r|bz2") as tar:
            for member in tar:
                _go_on(stop)
                name = left.pop(member.name.removeprefix("./"), "")
                if not name or not member.isfile():
                    continue
                (out / name).parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as src, (out / name).open("wb") as dst:  # type: ignore[union-attr]
                    while data := src.read(1 << 20):  # type: ignore[union-attr]
                        _go_on(stop)
                        dst.write(data)
                if not left:
                    break


__all__ = ["PACKS", "Fetch", "Pack", "PackError", "Packs", "Piece", "closing"]
