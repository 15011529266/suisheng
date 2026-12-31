"""The careful recognizer, the natural voices, and the models they need."""
from __future__ import annotations

import asyncio
import hashlib
import io
import subprocess
import sys
import tarfile
import threading
import time
from dataclasses import replace
from pathlib import Path

import httpx
import numpy as np
import pytest
from test_app import Ear, frames, listen, program  # noqa: F401

from skydive_agent.app import engine as engine_module
from skydive_agent.app import hearing, natural
from skydive_agent.app.hearing import Careful, louder, plausible
from skydive_agent.app.natural import (
    VOICES,
    Natural,
    Sound,
    even,
    numbers,
    pieces,
    speakable,
)
from skydive_agent.app.packs import PACKS, Fetch, Pack, PackError, Packs, Piece, closing
from skydive_agent.app.settings import Settings
from skydive_agent.app.speaker import Voices
from skydive_agent.app.voice import FRAME, Listener
from skydive_agent.app.weights import unsigned
from skydive_agent.skills.sound import as_order, names_near

# ------------------------------------------------------------------ models fetched in the background
A, B = b"a" * 5000, bytes(range(256)) * 40


def sha(data):
    return hashlib.sha256(data).hexdigest()


def packed(top="top", **files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:bz2") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name.replace('__', '/')}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


ARCHIVE = packed(a=A, sub__b=B, other=b"not wanted")
SINGLE = (Piece("a", len(A), sha(A), "https://one.test/a"), Piece("sub/b", len(B), sha(B), "https://one.test/b"))
WHOLE = (Piece("x.tar.bz2", len(ARCHIVE), sha(ARCHIVE), "https://two.test/x", "top"),)
FILES = {"/a": A, "/b": B, "/x": ARCHIVE}


class Net:
    """Serves the files. `cut`: every answer breaks off after so many bytes; `bad`: hosts that do not work."""

    def __init__(self, *, cut=0, bad=(), ranges=True, files=FILES):
        self.cut, self.bad, self.ranges, self.files, self.asked = cut, bad, ranges, files, []

    def __call__(self, req):
        self.asked.append((req.url.host, req.headers.get("range", "")))
        if req.url.host in self.bad:
            return httpx.Response(503)
        data, start = self.files[req.url.path], 0
        if self.ranges and (r := req.headers.get("range")):
            start = int(r[6:-1])
        body, head = data[start:], {"content-range": f"bytes {start}-{len(data) - 1}/{len(data)}"} if start else {}
        if self.cut:
            async def broken():
                yield body[: self.cut]
                if len(body) > self.cut:
                    raise httpx.ReadError("gone")
            return httpx.Response(206 if start else 200, headers=head, content=broken())
        return httpx.Response(206 if start else 200, headers=head, content=body)


def packs(tmp_path, net, *ways, names=("a", "sub/b")):
    return Packs(tmp_path, packs={"p": Pack("p", "试", names, ways, 20000)}, transport=httpx.MockTransport(net), pause_s=0)


def test_a_pack_is_there_only_when_it_is_complete(tmp_path):
    p, seen = packs(tmp_path, Net(), SINGLE), []
    assert p.ready("p") is None and p.ready("unknown") is None
    here = asyncio.run(p.get("p", lambda done, size: seen.append((done, size))))
    assert here == p.ready("p") and (here / "a").read_bytes() == A and (here / "sub/b").read_bytes() == B
    assert seen[-1] == (len(A) + len(B),) * 2 and not (tmp_path / "models/p.loading").exists()
    (here / "a").unlink()
    assert p.ready("p") is None


def test_an_archive_gives_only_what_is_needed(tmp_path):
    here = asyncio.run(packs(tmp_path, Net(), WHOLE).get("p"))
    assert sorted(x.name for x in here.rglob("*") if x.is_file()) == ["a", "b", "ready.txt"] and (here / "sub/b").read_bytes() == B


def test_a_broken_download_goes_on_where_it_stopped(tmp_path):
    net = Net(cut=3000)
    asyncio.run(packs(tmp_path, net, SINGLE).get("p"))
    assert [r for _, r in net.asked] == ["", "bytes=3000-", "", "bytes=3000-", "bytes=6000-", "bytes=9000-"]
    again = Net(cut=3000, ranges=False)  # a server that always starts at the beginning
    with pytest.raises(PackError):
        asyncio.run(packs(tmp_path / "2", again, SINGLE).get("p"))


def test_another_place_is_tried_when_one_does_not_work(tmp_path):
    net = Net(bad=("one.test",))
    assert asyncio.run(packs(tmp_path, net, SINGLE, WHOLE).get("p")).is_dir()
    assert {h for h, _ in net.asked} == {"one.test", "two.test"}


def test_other_files_than_the_pinned_ones_are_not_used(tmp_path):
    p = packs(tmp_path, Net(files={**FILES, "/a": b"b" * 5000}), SINGLE)
    with pytest.raises(PackError):
        asyncio.run(p.get("p"))
    assert p.ready("p") is None and not (tmp_path / "models/p").exists()


def test_a_full_disk_is_said_before_anything_is_fetched(tmp_path, monkeypatch):
    net = Net()
    monkeypatch.setattr("shutil.disk_usage", lambda path: type("U", (), {"free": 1000})())
    with pytest.raises(PackError, match="磁盘空间不够"):
        asyncio.run(packs(tmp_path, net, SINGLE).get("p"))
    assert net.asked == []


def test_a_pack_that_kills_the_program_twice_is_left_alone(tmp_path):
    p = packs(tmp_path, Net(), SINGLE)
    here = asyncio.run(p.get("p"))
    with p.trying("p"):
        pass
    assert p.ready("p") and not (here / "trying.txt").exists()
    for n in (1, 2):
        with pytest.raises(RuntimeError), p.trying("p"):
            raise RuntimeError  # stands for the end of the process
        assert (p.ready("p") is None) == (n == 2)
    assert p.broken("p") and asyncio.run(p.get("p")) == here and not p.broken("p")  # fetched anew


def test_closing_while_a_model_loads_is_no_crash(tmp_path):
    p = packs(tmp_path, Net(), SINGLE)
    mark = asyncio.run(p.get("p")) / "trying.txt"
    with p.trying("p"):
        closing()
        assert not mark.exists()
    with pytest.raises(RuntimeError), p.trying("p"):
        raise RuntimeError
    with p.trying("p"):
        assert mark.read_text("ascii") == "2"
        closing()
        assert mark.read_text("ascii") == "1" and p.ready("p")  # the real crash still counts
    assert not mark.exists()


def test_unpacking_ends_when_the_program_closes(tmp_path, monkeypatch):
    p, going = packs(tmp_path, Net(), WHOLE), threading.Event()
    unpack = Packs._unpack

    def slow(stop, *args):  # as on a real computer, where this takes a minute
        going.set()
        assert stop.wait(10)
        unpack(stop, *args)

    monkeypatch.setattr(p, "_unpack", slow)

    async def go():
        job = asyncio.ensure_future(p.get("p"))
        while not going.is_set():
            await asyncio.sleep(0.005)
        t0 = time.monotonic()
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert time.monotonic() - t0 < 1 and p.ready("p") is None and not (tmp_path / "models/p.loading/new/a").exists()

    asyncio.run(go())
    monkeypatch.undo()
    net = Net()
    p._transport = httpx.MockTransport(net)
    assert asyncio.run(p.get("p")).is_dir() and net.asked == []  # what was fetched is still there


def test_the_program_does_not_wait_for_a_library_when_it_closes():
    code = ("import sys, time; sys.path[:0] = ['windows', 'src']; import suisheng; from concurrent.futures import ThreadPoolExecutor\n"
            "ThreadPoolExecutor(1).submit(time.sleep, 30); print('bye'); suisheng.leave(3)")
    t0 = time.monotonic()
    done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=25)
    assert (done.returncode, done.stdout.strip()) == (3, "bye"), done.stderr
    assert time.monotonic() - t0 < 20


# -------------------------------------------------------- a small model, written by hand
def field(n: int, value: bytes | int) -> bytes:
    if isinstance(value, int):
        return bytes([n << 3, value])
    size = len(value)
    return bytes([n << 3 | 2]) + (bytes([size]) if size < 0x80 else bytes([size & 0x7F | 0x80, size >> 7])) + value


def model(kind=3, zero=b"\0\0", inputs=(b"x", b"w", b"zx", b"zw")) -> bytes:
    step = field(1, b"".join(field(1, i) for i in inputs) + field(2, b"y") + field(4, b"MatMulInteger"))
    other = field(1, field(1, b"x") + field(1, b"keep") + field(4, b"Add"))
    weights = field(5, field(1, 200 % 128) + field(2, kind) + field(8, b"w") + field(9, bytes([0, 1, 127, 129, 255] * 30)))
    zeros = field(5, field(1, 2) + field(2, kind) + field(5, zero) + field(8, b"zw"))
    keep = field(5, field(1, 2) + field(2, 3) + field(8, b"keep") + field(9, b"\1\2"))
    return field(1, 8) + field(7, step + weights + zeros + keep + other) + field(8, field(2, 17))


def test_a_model_is_rewritten_so_that_every_processor_counts_right(tmp_path):
    path = tmp_path / "用户 张三.onnx"
    path.write_bytes(model())
    assert unsigned(path) == 2
    new = path.read_bytes()
    assert len(new) == len(model()) and bytes([128, 129, 255, 1, 127] * 30) in new
    assert field(1, 2) + field(2, 2) + field(9, b"\x80\x80") + field(8, b"zw") in new  # the zero moves with the numbers
    assert field(2, 3) + field(8, b"keep") + field(9, b"\1\2") in new  # used by something else
    assert unsigned(path) == 0 and path.read_bytes() == new  # done once only
    for odd in (model(zero=b"\0\1"), model(inputs=(b"x", b"w")), model()[:-3], b"\x0b" * 40):
        path.write_bytes(odd)
        with pytest.raises((ValueError, IndexError)):
            unsigned(path)
        assert path.read_bytes() == odd


def test_a_pack_with_such_a_model_is_rewritten_before_it_is_used(tmp_path):
    data = model()
    way = (Piece("m.onnx", len(data), sha(data), "https://one.test/m"),)
    p = packs(tmp_path, Net(files={"/m": data}), way, names=("m.onnx",))
    plain = p.packs["p"].mark
    p.packs["p"] = replace(p.packs["p"], exact=("m.onnx",))
    assert p.packs["p"].mark != plain
    assert (asyncio.run(p.get("p")) / "m.onnx").read_bytes() not in (b"", data)
    p = packs(tmp_path / "2", Net(files={"/m": b"\x0b" * 9}), (Piece("m.onnx", 9, sha(b"\x0b" * 9), "https://one.test/m"),), names=("m.onnx",))
    p.packs["p"] = replace(p.packs["p"], exact=("m.onnx",))
    with pytest.raises(PackError):
        asyncio.run(p.get("p"))
    assert p.ready("p") is None


def test_the_real_packs_are_pinned_and_have_more_than_one_source():
    for pack in PACKS.values():
        hosts = {way[-1].url.split("/")[2] for way in pack.ways}
        assert len(hosts) >= 3 and all(len(p.sha256) == 64 and p.url.startswith("https://") and p.size for way in pack.ways for p in way), pack.id
        for way in pack.ways:  # everything that is needed is in every way
            assert any(p.top for p in way) or {p.name for p in way} == set(pack.names)
        assert pack.disk >= sum(p.size for p in pack.ways[1] if not p.top)
    assert {v.partition(":")[0] for v, _ in VOICES} <= set(PACKS) and hearing.PACK in PACKS


# ------------------------------------------------------------------ the careful recognizer
def with_careful(ear, *answers, steps=0):
    """The script of `Ear`, with a second recognizer that needs `steps` frames for an answer."""
    ear.again, left = [], list(answers)

    async def careful(pcm, quick):
        ear.again.append((len(pcm) // FRAME, quick))
        answer = left.pop(0) if len(left) > 1 else left[0]
        for _ in range(steps * 3):
            await asyncio.sleep(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    ear.lis._careful = careful
    return ear


def test_the_careful_recognizer_has_the_last_word():
    ear = listen(with_careful(Ear("打开危险"), "打开微信。"), ".20 V8 .20")
    assert ear.final == ["打开微信。"] and ear.lis.also == "打开危险" and len(ear.again) == 1 and "~打开危险" in ear.log
    ear = listen(with_careful(Ear("打开微信"), "打开微信。"), ".20 V8 .20")
    assert ear.final == ["打开微信。"] and ear.lis.also == ""  # the same sounds are nothing to mention


def test_a_known_command_does_not_wait_for_it():
    ear = listen(with_careful(Ear("停", complete=lambda t: t == "停"), "挺"), ".20 V8 .20")
    assert ear.final == ["停"] and ear.again == []


def test_noise_is_not_looked_at_twice():
    ear = listen(with_careful(Ear("嗯。"), "嗯，我今天去公园"), ".20 V8 .20")
    assert ear.final == ["noise"] and ear.again == []


def test_the_quick_result_counts_when_the_careful_one_fails():
    for answer in (RuntimeError("x"), "", "嗯。"):
        assert listen(with_careful(Ear("打开记事本"), answer), ".20 V8 .20").final == ["打开记事本"]


def test_a_breath_while_it_is_working_does_not_cut_the_sentence():
    # The pause is longer than the end of a sentence, but the answer was not there yet.
    ear = listen(with_careful(Ear("帮我写一段话", "帮我写一段话给老师请假"), "帮我写一段话", "帮我写一段话给老师请假", steps=20), f".20 V10 .{frames(480) + 6} V10 .60")
    assert ear.final == ["帮我写一段话给老师请假"]
    ear = listen(with_careful(Ear("帮我写一段话", "给老师请假"), "帮我写一段话", "给老师请假"), f".20 V10 .{frames(480) + 6} V10 .60")
    assert ear.final == ["帮我写一段话", "给老师请假"]  # it had answered, so the first part was over


def test_orders_that_sound_right_are_written_right():
    assert listen(Ear("大开记事本"), ".20 V8 .20").final == ["打开记事本"]
    ear = Ear("大开记事本")
    ear.lis._literal = lambda: True  # dictation: only what was said
    assert listen(ear, ".20 V8 .20").final == ["大开记事本"]
    for heard, meant in (("大开简映，新建项目", "打开简映，新建项目"), ("切换道微信", "切换到微信"), ("然后大开设置", "然后打开设置"), ("推出微信", "退出微信"), ("打开设治理的蓝牙", "打开设置里的蓝牙"), ("随声，大开微信", "随声，打开微信"),
                         ("大开眼界", "大开眼界"), ("我家大门大开着", "我家大门大开着"), ("打开微信", "打开微信"), ("", "")):
        assert as_order(heard) == meant


def test_names_that_sound_like_a_part_of_the_sentence():
    names = ["微信", "钉钉", "网易云音乐", "剪映", "哔哩哔哩", "设置", "WPS", "百度网盘"]
    assert names_near("切换到危险", names) == ["微信"] and names_near("把丁丁最小化", names) == ["钉钉"]
    assert names_near("大开网易云音界", names)[0] == "网易云音乐" and names_near("现在几点了", names) == [] == names_near("", names)


def test_something_made_up_is_not_taken():
    assert plausible("打开危险", "打开微信") and plausible("停", "停。") and plausible("大开网易云音界", "打开网易云音乐")
    assert not plausible("打开微信", "") and not plausible("打开微信", "感谢您的观看，请不吝点赞订阅转发打赏支持明镜与点点栏目")
    assert not plausible("今天天气怎么样啊", "购买商品请联系客服")


class Model:
    """Stands for the library."""

    def __init__(self, text="打开微信", takes=0.0):
        self.text, self.takes, self.words = text, takes, []

    def create_stream(self):
        model = self

        class Stream:
            result = type("R", (), {"text": self.text})()

            def set_option(self, key, value): model.words.append((key, value))
            def accept_waveform(self, rate, x): assert rate == 16000 and x.dtype == np.float32

        return Stream()

    def decode_stream(self, stream):
        time.sleep(self.takes)


def test_the_careful_recognizer_loads_once_rests_and_wakes(tmp_path):
    made = []

    async def go():
        ear = Careful(tmp_path, load=lambda folder: made.append(Model()) or made[-1])
        assert not ear.awake
        await ear.wake()
        assert ear.awake and await ear.hear(b"\1\0" * 16000, ["微信", "剪映"]) == "打开微信" and made[0].words == [("hotwords", "微信,剪映")]
        ear.rest(100)
        await ear.wake()
        assert len(made) == 1
        ear.rest(-1)  # some clocks only move every 16 ms
        for _ in range(100):
            await asyncio.sleep(0.005)
            if not ear.awake:
                break
        assert not ear.awake and await ear.hear(b"\1\0" * 16000) == "打开微信" and len(made) == 2
        ear.close()

    asyncio.run(go())


def test_a_slow_computer_is_noticed(tmp_path, monkeypatch):
    async def go():
        ear = Careful(tmp_path, load=lambda folder: Model(takes=0.0))
        await ear.wake()
        ear._model.takes, wait = 0.05, asyncio.wait
        monkeypatch.setattr(asyncio, "wait", lambda fs, timeout=None: wait(fs, timeout=0.005 if timeout else None))
        assert [await ear.hear(b"\0\0" * 1600) for _ in range(2)] == ["", ""] and ear.slow == 2
        monkeypatch.undo()
        assert await ear.hear(b"\0\0" * 1600) == "打开微信" and ear.slow == 0
        ear.close()

    asyncio.run(go())


def test_a_quiet_microphone_is_made_louder():
    t = np.arange(16000) / 16000
    quiet, loud = ((np.sin(440 * t) * a).astype(np.int16).tobytes() for a in (600, 20000))
    assert 0.2 < np.abs(louder(quiet)).max() <= 0.55 and np.abs(louder(loud)).max() == pytest.approx(20000 / 32768, abs=0.01) and len(louder(b"")) == 0


# ------------------------------------------------------------------ the voices
def test_what_is_written_and_what_is_read_out():
    for text, spoken in (("音量 30%", "音量 百分之三十"), ("“微信”已最小化", "微信 已最小化"), ("还剩 12.5 GB", "还剩 十二点五 g"), ("现在 14:05", "现在 十四点零五分"), ("9:00 开会", "九点 开会"),
                         ("2026-12-31 到期", "二零二六年十二月三十一日 到期"), ("存成了 周报.docx", "存成了 周报"), ("CPU 占用高", "c p u 占用高"), ("打开了 https://www.bilibili.com/", "打开了 哔哩哔哩 点 com"),
                         ("Word 和 QQ", "word 和 q q"), ("1920×1080", "一千九百二十乘一千零八十"), ("气温 -3℃", "气温 零下三度")):
        assert speakable(text) == spoken, text


def test_numbers_are_read_like_a_person_would():
    for text, spoken in (("0", "零"), ("10", "十"), ("15 分钟", "十五 分钟"), ("20", "二十"), ("110", "一百一十"), ("105", "一百零五"), ("2000", "两千"), ("1200", "一千二百"), ("250", "两百五十"), ("20000", "两万"), ("10086", "一万零八十六"), ("120000", "十二万"), ("30500", "三万零五百"),
                         ("2个文件", "两个文件"), ("2 个", "两 个"), ("12个", "十二个"), ("第2个", "第二个"), ("12月2日", "十二月二日"), ("2点", "两点"), ("10点2分", "十点二分"), ("2026年", "二零二六年"), ("1,234 元", "一千二百三十四 元"),
                         ("0.5.0", "零点五点零"), ("3.14", "三点一四"), ("13800138000", "一三八零零一三八零零零"), ("007", "零零七"), ("1-3 页", "一到三 页"), ("-5", "负五"), ("没有数字", "没有数字"), ("", "")):
        assert numbers(text) == spoken, text


def test_a_long_answer_is_cut_where_one_breathes():
    text = "好的，已经把截图都放到桌面的新文件夹里了。你看一下对不对？没问题我就继续整理下载文件夹，再把重复的文件列出来给你看。"
    parts = pieces(text)
    assert "".join(parts) == text and parts[0] == "好的，" and all(len(p) <= 45 for p in parts)
    assert pieces("共 3.5 元，对吧") == ["共 3.5 元，", "对吧"] and pieces("。。。") == [] == pieces("")


def test_every_voice_is_equally_loud():
    x = np.sin(np.arange(24000) / 20).astype(np.float32)
    a, b = even(x * 0.02), even(x * 0.9)
    assert np.sqrt((a**2).mean()) == pytest.approx(np.sqrt((b**2).mean()), rel=0.2) and np.abs(even(x * 3)).max() <= 0.93 and not even(np.zeros(10)).any()


class Out:
    """Stands for the loudspeaker."""

    made: list = []

    def __init__(self, rate):
        self.rate, self.played, self.closed, self.long = rate, [], None, False
        Out.made.append(self)

    def play(self, x, rate): self.played.append((len(x), rate))
    def busy(self): return self.long
    def close(self, now=True): self.closed = now


class Tts:
    def __init__(self, takes=0.0):
        self.asked, self.takes = [], takes

    def generate(self, text, sid=0, speed=1.0):
        self.asked.append((text, sid, speed))
        time.sleep(self.takes)
        return type("A", (), {"samples": [0.1] * 2400, "sample_rate": 24000})()


def voices(*ready, takes=0.0):
    Out.made, tts = [], {}
    n = Natural(lambda p: p if p in ready else None, load=lambda folder, pack: tts.setdefault(pack, Tts(takes)), sound=Out)
    return n, tts


def over(n, s=3.0):
    end = time.monotonic() + s
    while n.busy() and time.monotonic() < end:
        time.sleep(0.005)
    return not n.busy()


def test_an_answer_is_spoken_piece_by_piece():
    n, tts = voices("kokoro", takes=0.02)
    n.start("好的，已经打开微信了。要给谁发消息？", "kokoro:9", 1.25)
    assert n.busy() and over(n)
    assert [a[0] for a in tts["kokoro"].asked[1:]] == ["好的，", "已经打开微信了。要给谁发消息？"] and {a[1:] for a in tts["kokoro"].asked[1:]} == {(9, 1.25)}
    assert len(Out.made[0].played) == 2 and Out.made[0].closed is False
    n.start("好的，已经打开微信了。要给谁发消息？", "kokoro:9", 1.25)
    assert over(n) and len(tts["kokoro"].asked) == 3  # known by heart now


def test_speaking_stops_at_once():
    n, tts = voices("kokoro", takes=0.05)
    n.start("第一句话说完了。第二句话也说完了，后面还有很多很多很多的话要说。第三句。", "", 1.0)
    time.sleep(0.12)
    n.stop()
    assert not n.busy()
    time.sleep(0.15)
    asked = len(tts["kokoro"].asked)
    time.sleep(0.1)
    assert len(tts["kokoro"].asked) == asked <= 4 and all(o.closed for o in Out.made)
    n.start("新的话。", "", 1.0)
    n.start("更新的话。", "", 1.0)  # only the last one counts
    assert over(n) and [len(o.played) for o in Out.made][-1] == 1


def test_which_voice_is_used():
    n, _ = voices()
    assert n.pick("") == "" == n.pick("kokoro:9") and not n.has("Microsoft Huihui") and n.has("matcha")
    with pytest.raises(LookupError):
        n.start("好", "", 1.0)
    n, _ = voices("kokoro", "matcha")
    assert n.pick("") == VOICES[0][0] and n.pick("kokoro:9") == "kokoro:9" and n.pick("matcha") == "matcha" and n.pick("Microsoft Huihui") == ""
    n.pace["kokoro"] = natural.TOO_SLOW + 0.1  # too much for this computer
    assert n.pick("") == "matcha" and n.pick("kokoro:9") == "kokoro:9"
    assert voices("matcha")[0].pick("kokoro:9") == "matcha"  # better than none


class Windows:
    def __init__(self): self.said, self.on = [], False
    def voices(self): return [("Huihui", True)]
    def start(self, text, voice, speed): self.said.append((text, voice)); self.on = True
    def busy(self): return self.on
    def stop(self): self.on = False


def test_windows_speaks_until_the_natural_voices_are_there():
    ready = set()
    n = Natural(lambda p: p if p in ready else None, load=lambda folder, pack: Tts(), sound=Out)
    w = Windows()
    v = Voices(n, w)
    v.start("一", "", 1.0)
    v.start("二", "kokoro:9", 1.0)
    v.start("三", "Huihui", 1.0)
    assert w.said == [("一", ""), ("二", ""), ("三", "Huihui")] and v.busy() and v.voices() == [("Huihui", True)]
    ready.add("kokoro")
    v.start("四", "", 1.0)
    assert len(w.said) == 3 and not w.on and over(v)
    v.start("五", "Huihui", 1.0)
    assert w.said[-1] == ("五", "Huihui")


class Sd:
    """Stands for `sounddevice`."""

    def __init__(self, rates=(24000, 48000)):
        self.rates, self.log = rates, []

    def query_devices(self, kind=None):
        return {"default_samplerate": 48000.0}

    def OutputStream(self, *, samplerate, callback, **kw):  # noqa: N802
        if samplerate not in self.rates:
            raise ValueError("Invalid sample rate")
        sd = self

        class Stream:
            latency = 0.0
            def start(self): sd.log.append(("start", samplerate))
            def stop(self): sd.log.append("stop")
            def abort(self): sd.log.append("abort")
            def close(self): sd.log.append("close")

        self.more = callback
        return Stream()


def test_the_loudspeaker_gets_the_pieces_without_a_gap():
    sd = Sd()
    s = Sound(24000, sd=sd)
    s.play(np.arange(1, 6, dtype=np.float32), 24000)
    s.play(np.arange(6, 9, dtype=np.float32), 24000)
    out = np.full((6, 1), 9.0, np.float32)
    s._more(out, 6, None, None)
    assert out[:, 0].tolist() == [1, 2, 3, 4, 5, 6] and s.busy()
    s._more(out, 6, None, None)
    assert out[:, 0].tolist() == [7, 8, 0, 0, 0, 0]
    time.sleep(0.01)
    assert not s.busy()
    s.close(now=True)
    assert sd.log == [("start", 24000), "abort", "close"]
    other = Sound(24000, sd=Sd(rates=(48000,)))  # a device that takes only its own rate
    other.play(np.ones(240, np.float32), 24000)
    assert other.rate == 48000 and len(other._left[0]) == 480


def test_a_listener_without_the_careful_recognizer_still_works():
    lis = Listener(lambda win: 0.0, lambda pcm: None)
    lis.feed(b"\0" * FRAME * 3)
    assert not lis.in_speech


# ------------------------------------------------------------------ in the engine
class Second:
    """Stands for `Careful`."""

    awake, slow = True, 0

    def __init__(self, text): self.text, self.asked, self.closed = text, [], False
    def close(self): self.closed = True

    async def hear(self, pcm, names=()):
        self.asked.append(tuple(names))
        return self.text


def careful(p, text):
    p.engine._ear = Second(text)
    p.engine.listener._careful = p.engine._listen_again
    return p.engine._ear


def test_a_misheard_order_is_done_as_it_was_meant(program):  # noqa: F811
    p = program()
    p.engine._names = lambda: ["微信", "钉钉", "剪映"]
    ear = careful(p, "切换到微信。")
    p.do(p.engine.toggle_mic)
    p.say("切换道危险", then=".40")
    end = time.monotonic() + 8
    while not any(e[0] == "task" for e in list(p.events.queue)) and time.monotonic() < end:
        p.engine._audio_in(b"\0" * FRAME)  # a real microphone does not stop either
        time.sleep(0.03)
    assert "微信" in p.wait("task")[1] and ear.asked == [("微信",)]


def test_what_is_not_said_to_us_is_not_looked_at_twice(program):  # noqa: F811
    p = program(settings=Settings(listen="wake"))
    ear = careful(p, "随声，打开微信")
    p.do(p.engine.toggle_mic)
    p.do(p.engine._doze)
    p.engine._for_us = False  # as when somebody begins to speak now
    assert p.do(p.engine._listen_again, b"\0" * 3200, "我今天去了公园") == "我今天去了公园" and ear.asked == []
    assert p.do(p.engine._listen_again, b"\0" * 3200, "谁深打开危险") == "随声，打开微信" and len(ear.asked) == 1
    ear.text = "感谢您的观看，请不吝点赞订阅转发打赏支持明镜与点点栏目"
    assert p.do(p.engine._listen_again, b"\0" * 3200, "随声，打开微信") == "随声，打开微信"


def test_a_computer_that_is_too_slow_goes_back_to_the_quick_one(program):  # noqa: F811
    p = program()
    ear = careful(p, "")
    ear.slow = hearing.MOST_SLOW
    assert p.do(p.engine._listen_again, b"\0" * 3200, "打开微信") == "打开微信"
    assert "太慢" in p.wait("notice")[1] and ear.closed and p.engine._ear is None and p.engine.settings.slow_hearing
    p.wait("settings")
    assert p.store.load().slow_hearing and p.engine.no_ear() == "slow"
    s = p.store.load()
    s.recognizer = "fast"
    p.do(p.engine.apply, s)
    s.recognizer = "auto"
    p.do(p.engine.apply, s)
    assert not p.engine.settings.slow_hearing


@pytest.fixture
def loading(program, tmp_path, monkeypatch):  # noqa: F811
    """An engine that may fetch two small packs."""
    def make(net, **settings):
        monkeypatch.setattr(engine_module, "Packs", lambda folder: Packs(folder, packs={i: Pack(i, t, ("a", "sub/b"), (SINGLE,), 20000) for i, t in (("funasr-nano", "更准的识别"), ("kokoro", "好听的声音"))},
                                                                         transport=httpx.MockTransport(net), pause_s=0))
        p = program(settings=Settings(**settings))
        p.engine.updater.root = tmp_path
        p.wanted = ["funasr-nano", "kokoro"]
        monkeypatch.setattr(p.engine, "wanted_packs", lambda: p.wanted)
        return p
    return make


def test_the_larger_models_come_by_themselves(loading):
    p = loading(Net())
    p.do(p.engine._get_packs)
    said = [e[1] for e in p.events.queue if e[0] == "notice"]
    assert "正在后台下载更准的识别和好听的声音" in said[0] and "已经换上了" in said[1] and "试听" in said[2] and len(said) == 3
    assert {k: f.kind for k, f in p.engine.fetches.items()} == {"funasr-nano": "ready", "kokoro": "ready"} and any(e[0] == "packs" for e in p.events.queue)
    p.do(p.engine._get_packs)
    assert len([e for e in p.events.queue if e[0] == "notice"]) == 3  # nothing left to do


def test_nothing_is_fetched_when_everything_stays_here(loading):
    net = Net()
    p = loading(net, use="local")
    p.do(p.engine._get_packs)
    assert net.asked == []


def test_a_download_can_be_stopped_and_taken_up_again(loading):
    p = loading(Net())
    p.wanted = ["kokoro"]
    p.do(p.engine.fetch_stop, "kokoro")
    p.do(p.engine._get_packs)
    assert p.engine.fetches["kokoro"].kind == "off" and p.store.load().no_packs == ["kokoro"] and p.engine.packs.ready("kokoro") is None
    p.do(p.engine.fetch, "kokoro", True)
    assert p.engine.fetches["kokoro"].kind == "ready" and p.store.load().no_packs == []


def test_a_failed_download_says_why(loading):
    p = loading(Net(bad=("one.test",)))
    p.do(p.engine.fetch, "kokoro")
    f = p.engine.fetches["kokoro"]
    assert isinstance(f, Fetch) and f.kind == "failed" and f.text


def test_a_voice_is_fetched_before_it_can_be_heard(loading):
    p = loading(Net())
    p.do(p.engine.try_voice, "")
    assert p.mouth.said[-1:] == [natural.SAMPLE]
    n = len(p.mouth.said)
    p.do(p.engine.try_voice, "kokoro:9")
    assert "正在下载" in p.wait("notice")[1]
    end = time.monotonic() + 5
    while len(p.mouth.said) == n and time.monotonic() < end:
        time.sleep(0.01)
    assert p.mouth.said[n:] == [natural.SAMPLE]


def test_what_was_understood_is_shown_and_kept(program):  # noqa: F811
    p = program('goal "把标题改成日报"\nfill {标题} "日报"\ndone "改好了"')
    p.do(p.engine.submit, "那个标题啊，给我弄成日报，再看看对不对", "voice")
    assert p.wait("understood")[1] == "把标题改成日报"
    p.ended("那个标题啊，给我弄成日报，再看看对不对")
    assert p.engine.history[0].meant == "把标题改成日报"
