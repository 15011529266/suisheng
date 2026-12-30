"""Updates from inside the program, without a network: GitHub is played by a function."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_app import Program, program  # noqa: E402, F401

from skydive_agent.app import engine as engine_module  # noqa: E402
from skydive_agent.app import update  # noqa: E402
from skydive_agent.app.settings import Settings  # noqa: E402
from skydive_agent.app.update import FULL, SMALL, UpdateError, Updater, _Again, number, read_news  # noqa: E402

RUNTIME = "0123456789abcdef"
FILES = {FULL: b"MZ all of it " * 9000, SMALL: b"MZ the program " * 700}


def announced(version="9.1.0", runtime=RUNTIME, **more):
    entry = lambda name: {"name": name, "size": len(FILES[name]), "sha256": hashlib.sha256(FILES[name]).hexdigest(), "disk": 1000}  # noqa: E731
    return {"version": version, "runtime": runtime, "full": entry(FULL), "small": entry(SMALL), "news": ["更快", "更准"], **more}


class GitHub:
    """Both ways to the files. `dead`: hosts that do not answer; `cut`: the first answers for a file end after so many bytes."""

    def __init__(self, version="9.1.0", *, dead=(), cut=(), files=None, **more):
        self.files = {**FILES, "update.json": json.dumps(announced(version, **more)).encode(), **(files or {})}
        self.version, self.dead, self.cut, self.asked = version, dead, list(cut), []
        self.elsewhere = ""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        self.asked.append((host, path, request.headers.get("range", "")))
        assert set(request.headers) <= {"host", "accept", "accept-encoding", "connection", "user-agent", "range"} and request.headers["user-agent"] == "SuiSheng"
        if host in self.dead:
            raise httpx.ConnectTimeout("no answer", request=request)
        if host == "github.com" and (m := re.fullmatch(r"/15011529266/suisheng/releases/(?:latest/download|download/v([\d.]+))/([\w.-]+)", path)):
            assert m[1] in (None, self.version)
            return httpx.Response(302, headers={"location": self.elsewhere or f"https://release-assets.githubusercontent.com/x/{m[2]}?sig=1"})
        if host == "api.github.com" and re.fullmatch(rf"/repos/15011529266/suisheng/releases/(latest|tags/v{re.escape(self.version)})", path):
            return httpx.Response(200, json={"assets": [{"name": n, "url": f"https://api.github.com/repos/15011529266/suisheng/releases/assets/{i}"} for i, n in enumerate(self.files)]})
        if host == "api.github.com":
            assert request.headers["accept"] == "application/octet-stream"
            return httpx.Response(302, headers={"location": f"https://release-assets.githubusercontent.com/x/{list(self.files)[int(path.rsplit('/', 1)[1])]}"})
        data = self.files.get(path.rsplit("/", 1)[1])
        if host != "release-assets.githubusercontent.com" or data is None:
            return httpx.Response(404)
        start = int(m[1]) if (m := re.fullmatch(r"bytes=(\d+)-", request.headers.get("range", ""))) else 0
        if self.cut and path.endswith(".exe"):
            most = self.cut.pop(0)

            async def broken():
                yield data[start : start + most]
                raise httpx.ReadError("gone")

            body = broken()
        else:
            body = data[start:]
        return httpx.Response(206 if start else 200, headers={"content-range": f"bytes {start}-{len(data) - 1}/{len(data)}"} if start else {}, content=body)


@pytest.fixture
def installed(tmp_path):
    root = tmp_path / "Program Files" / "SuiSheng"
    root.mkdir(parents=True)
    (root / "runtime.txt").write_text(RUNTIME)

    def make(hub, version="0.3.0", **kw):
        return Updater(tmp_path / "update", version=version, root=root, transport=httpx.MockTransport(hub), pause_s=0, **kw)

    make.root = root
    return make


def test_versions_are_compared_as_numbers():
    assert number("0.10.0") > number("0.9.9") and number("1.0") == number("1.0.0") and number("0.3.1") > number("0.3")


@pytest.mark.parametrize(("here", "there", "newer"), [("0.3.0", "0.3.1", True), ("0.3.0", "0.3.0", False), ("0.10.0", "0.9.0", False), ("0.9.0", "0.10.0", True)])
def test_only_a_higher_version_is_offered(installed, here, there, newer):
    found = asyncio.run(installed(GitHub(there), here).look())
    assert (found is not None) == newer
    assert not newer or (found.version == there and found.news == ("更快", "更准"))


def test_the_small_package_is_enough_when_python_and_the_speech_model_are_the_same(installed):
    u = installed(GitHub())
    release = asyncio.run(u.look())
    assert release.fitting(u.runtime).name == SMALL
    (installed.root / "runtime.txt").write_text("fedcba9876543210")
    assert release.fitting(u.runtime).name == FULL
    (installed.root / "runtime.txt").unlink()
    assert release.fitting(u.runtime).name == FULL
    assert asyncio.run(installed(GitHub(runtime="")).look()).fitting("").name == FULL


def test_a_download_is_checked_and_not_repeated(installed):
    hub, seen = GitHub(), []
    u = installed(hub)

    async def run():
        r = await u.look()
        return r, await u.fetch(r, lambda done, size: seen.append((done, size)))

    release, path = asyncio.run(run())
    assert path.read_bytes() == FILES[SMALL] and seen[-1] == (len(FILES[SMALL]),) * 2 and seen == sorted(seen)
    before = len(hub.asked)
    assert asyncio.run(u.fetch(release)) == path and len(hub.asked) == before
    path.write_bytes(b"something else")
    assert asyncio.run(u.fetch(release)).read_bytes() == FILES[SMALL]


def test_a_broken_download_goes_on_where_it_stopped(installed):
    hub = GitHub(cut=[4000, 1000, 0, 0])
    u = installed(hub)

    async def run():
        return await u.fetch(await u.look())

    assert asyncio.run(run()).read_bytes() == FILES[SMALL]
    assert [r for _h, p, r in hub.asked if p.startswith("/x/") and p.endswith(".exe")] == ["", "bytes=4000-", "bytes=5000-", "bytes=5000-", "bytes=5000-"]


def test_it_goes_on_after_the_program_was_closed(installed):
    hub = GitHub(cut=[4000] + [0] * 20)
    release = asyncio.run(installed(hub).look())
    with pytest.raises(UpdateError, match="接着下"):
        asyncio.run(installed(hub).fetch(release))
    hub.cut.clear()
    hub.asked.clear()
    assert asyncio.run(installed(hub).fetch(release)).read_bytes() == FILES[SMALL]
    assert hub.asked[-1][2] == "bytes=4000-"


@pytest.mark.parametrize("dead", ["github.com", "api.github.com"])
def test_one_blocked_way_is_no_problem(installed, dead):
    hub = GitHub(dead=(dead,))
    u = installed(hub)

    async def run():
        return await u.fetch(await u.look())

    assert asyncio.run(run()).read_bytes() == FILES[SMALL]
    assert sum(h == dead for h, _p, _r in hub.asked) <= 1  # it is not tried again for the next file


def test_without_a_network_there_is_a_plain_sentence(installed):
    with pytest.raises(UpdateError, match="连不上 GitHub"):
        asyncio.run(installed(GitHub(dead=("github.com", "api.github.com"))).look())


def test_a_file_that_is_not_the_announced_one_is_thrown_away(installed, tmp_path):
    u = installed(GitHub(files={SMALL: b"MZ something els" + FILES[SMALL][16:]}))

    async def run():
        await u.fetch(await u.look())

    with pytest.raises(UpdateError, match="不一样"):
        asyncio.run(run())
    assert not list((tmp_path / "update").iterdir())


def test_a_file_that_does_not_end_is_cut_off(installed, tmp_path):
    u = installed(GitHub(files={SMALL: FILES[SMALL] + b"more" * 100000}))

    async def run():
        await u.fetch(await u.look())

    with pytest.raises(UpdateError):
        asyncio.run(run())
    assert not list((tmp_path / "update").glob("*.exe"))


@pytest.mark.parametrize("url", ["http://github.com/x", "https://github.com.evil.example/x", "https://evil.example/github.com", "https://githubusercontent.com.evil.example/", "file:///C:/x.exe",
                                 "https://evilgithubusercontent.com/x", "https://github.com:8443/x", "https://github.com@evil.example/x"])
def test_only_github_is_followed(installed, url):
    hub = GitHub(dead=("api.github.com",))
    hub.elsewhere = url
    with pytest.raises(UpdateError):
        asyncio.run(installed(hub).look())
    assert {h for h, _p, _r in hub.asked} == {"github.com", "api.github.com"}


@pytest.mark.parametrize("change", [{"version": "new"}, {"version": "1.0; rm"}, {"version": 3}, {"full": None}, {"full": {"name": "../x.exe", "size": 5, "sha256": "0" * 64}}, {"small": {"name": SMALL, "size": -1, "sha256": "0" * 64}},
                                    {"small": {"name": SMALL, "size": 5, "sha256": "xyz"}}, {"small": {"name": "calc.exe", "size": 5, "sha256": "0" * 64}}, {"small": {"name": SMALL, "size": 1 << 40, "sha256": "0" * 64}}])
def test_a_strange_announcement_is_refused(change):
    with pytest.raises(_Again):
        read_news(json.dumps({**announced(), **change}).encode())


def test_no_room_on_the_disk(installed, monkeypatch):
    monkeypatch.setattr(update.shutil, "disk_usage", lambda p: type("U", (), {"free": 1000})())
    u = installed(GitHub())

    async def run():
        await u.fetch(await u.look())

    with pytest.raises(UpdateError, match="磁盘空间不够"):
        asyncio.run(run())


def test_downloads_of_other_versions_are_removed_and_nothing_else(installed, tmp_path):
    folder = tmp_path / "update"
    folder.mkdir()
    for name in ("00112233445566aa-SuiSheng-Update.exe", "00112233445566aa.part", "mine.exe"):
        (folder / name).write_bytes(b"x")
    u = installed(GitHub())

    async def run():
        return await u.fetch(await u.look())

    path = asyncio.run(run())
    assert {p.name for p in folder.iterdir()} == {path.name, "mine.exe"}
    u.tidy()
    assert {p.name for p in folder.iterdir()} == {"mine.exe"}


def test_the_installer_gets_the_folder_in_the_way_it_wants_it(installed):
    assert installed(GitHub()).command(Path("C:/a b/x.exe")).endswith(f'x.exe" /UPDATE /D={installed.root}')


def test_a_file_changed_after_the_download_is_not_started(installed, monkeypatch):
    monkeypatch.setattr(update.sys, "platform", "win32")
    monkeypatch.setattr(update.subprocess, "Popen", lambda *a, **kw: pytest.fail("started"))
    u = installed(GitHub())

    async def run():
        r = await u.look()
        return r, await u.fetch(r)

    release, path = asyncio.run(run())
    path.write_bytes(b"MZ evil")
    with pytest.raises(UpdateError, match="改动"):
        u.install(path, release)
    assert not path.exists()


# ------------------------------------------------------------------ in the engine
class Installer:
    code = None

    def poll(self):
        return self.code


@pytest.fixture
def ready(program, installed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine_module, "FIRST_LOOK_S", 0.05)

    def make(hub, *a, first=True, **kw):
        monkeypatch.setattr(engine_module, "Updater", lambda folder: installed(hub))
        p = program(*a, **kw)
        p.started = []
        p.engine.updater.install = lambda setup, release: p.started.append((setup, release.version)) or Installer()
        return p

    return make


def until(what):
    end = time.monotonic() + 5
    while not what():
        assert time.monotonic() < end, "nothing happened"
        time.sleep(0.01)


def news(p, kind):
    while True:
        if (n := p.wait("update")[1]).kind == kind:
            return n


def test_a_new_version_is_found_loaded_and_installed(ready):
    p = ready(GitHub())
    n = news(p, "found")
    assert (n.version, n.lines, n.size, n.asked) == ("9.1.0", ("更快", "更准"), len(FILES[SMALL]), False)
    p.do(p.engine.update_now)
    assert news(p, "ready").version == "9.1.0" and not p.started  # the windows may still hold something unsaved
    p.do(p.engine.update_install)
    news(p, "installing")
    until(lambda: p.started)
    assert p.started[0][1] == "9.1.0" and p.started[0][0].read_bytes() == FILES[SMALL]


def test_an_installer_that_gives_up_is_reported(ready):
    p = ready(GitHub())
    news(p, "found")
    p.do(p.engine.update_now)
    news(p, "ready")
    gone = Installer()
    gone.code = 5
    p.engine.updater.install = lambda setup, release: gone
    p.do(p.engine.update_install)
    assert "可以接着用" in news(p, "failed").text


@pytest.mark.parametrize("settings", [Settings(look_for_updates=False), Settings(use="local")])
def test_it_does_not_look_by_itself_when_that_is_not_wanted(ready, settings):
    hub = GitHub()
    p = ready(hub, settings=settings)
    asyncio.run(asyncio.sleep(0.3))
    assert not hub.asked
    p.do(p.engine.update_look, True)
    assert news(p, "found").asked


def test_an_update_waits_for_the_end_of_the_task(ready):
    p = ready(GitHub())
    news(p, "found")
    p.do(p.engine.submit, "开始听写")
    p.do(p.engine.update_now)
    news(p, "waiting")
    p.do(p.engine.submit, "停止听写")
    news(p, "ready")


def test_a_download_can_be_stopped(ready):
    p = ready(GitHub())
    news(p, "found")
    p.do(p.engine.submit, "开始听写")
    p.do(p.engine.update_now)
    news(p, "waiting")
    p.do(p.engine.update_cancel)
    news(p, "found")
    p.do(p.engine.submit, "停止听写")
    asyncio.run(asyncio.sleep(0.5))
    assert p.engine.news.kind == "found" and not p.started


def test_later_is_remembered(ready):
    p = ready(GitHub())
    news(p, "found")
    p.do(p.engine.update_later)
    p.wait("settings")
    assert p.store.load().update_later == "9.1.0"


@pytest.mark.parametrize(("text", "kind"), [("检查一下随声有没有新版", "found"), ("更新随声", "ready"), ("把随声更新到最新版", "ready"), ("随声升级一下", "ready"), ("帮我更新一下随声吧", "ready")])
def test_it_can_be_asked_for_in_words(ready, text, kind):
    p = ready(GitHub(), settings=Settings(look_for_updates=False))
    p.do(p.engine.submit, text)
    assert news(p, kind).version == "9.1.0"


@pytest.mark.parametrize("text", ["更新这个表格", "更新一下", "检查更新", "打开随声", "更新随声里的流程"])
def test_other_updates_belong_to_the_model(text):
    assert not engine_module._UPDATE.match(text)


def test_an_error_nobody_asked_about_is_not_marked_as_asked(ready):
    p = ready(GitHub(dead=("github.com", "api.github.com")))
    assert not news(p, "failed").asked
    p.do(p.engine.update_look, True)
    assert news(p, "failed").asked


def test_a_copy_that_runs_from_source_does_not_look_and_does_not_install(program):  # noqa: F811
    p = program()
    assert p.engine.updater.root is None
    p.do(p.engine.update_now)
    assert "源码" in news(p, "failed").text
