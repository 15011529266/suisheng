"""The program without its windows: settings on disk, listening, and the engine on its own thread."""
from __future__ import annotations

import asyncio
import json
import queue
import re
import struct
import threading
import time

import pytest
from fake_desktop import Control, Window, wechat
from test_desk import Kit, form
from test_pilot import Model
from test_skills import System

from skydive_agent.app import engine as engine_module
from skydive_agent.app.engine import Engine, Parts
from skydive_agent.app.log import LogFile, clean
from skydive_agent.app.settings import Settings, Store, VendorChoice
from skydive_agent.app.speaker import Speaker
from skydive_agent.app.voice import FRAME, FRAME_MS, Listener, MicError, Microphone, called, fix_words, goes_on, is_echo, is_noise, lesson, Resampler
from skydive_agent.llm.errors import ModelError


# ------------------------------------------------------------------ settings
class Box:
    """Stands for DPAPI: another "account" cannot open it."""

    persistent = True

    def __init__(self, account="me"):
        self.account = account

    def lock(self, plain):
        return f"{self.account}:{plain[::-1]}"

    def unlock(self, sealed):
        who, _, text = sealed.partition(":")
        return text[::-1] if who == self.account else ""


def test_plan_first_from_an_older_version_is_switched_off_once(tmp_path):
    store = Store(tmp_path, Box())
    (tmp_path / "suisheng.json").write_text('{"mode": "plan", "speed": 1.25}', "utf-8")
    s = store.load()
    assert (s.mode, s.speed) == ("drive", 1.25)
    s.mode = "plan"  # chosen again: that is what the user wants
    store.save(s)
    assert store.load().mode == "plan"
    (tmp_path / "suisheng.json").write_text('{"mode": "guide"}', "utf-8")
    assert store.load().mode == "guide"


def test_settings_survive_a_restart_and_the_key_is_never_readable(tmp_path):
    s = Settings(vendor="qwen", mode="plan", blocked=["网银"], speed=1.2, bar_pos=[5, 6], chats={"wechat.exe": "never"})
    s.vendors["qwen"] = VendorChoice(model="qwen4-max", key=" sk-secret-123456 \n", coords={"qwen4-max": "pixel"})
    s.vendors["claude"] = VendorChoice(key="sk-ant-other")
    Store(tmp_path, Box()).save(s)
    raw = (tmp_path / "suisheng.json").read_text("utf-8")
    assert "secret" not in raw and "sk-ant-other" not in raw
    back = Store(tmp_path, Box()).load()
    assert back.vendors["qwen"].key == "sk-secret-123456" and back.vendors["claude"].key == "sk-ant-other"
    s.vendors["qwen"].key = "sk-secret-123456"
    assert back == s
    assert back.model().key == "sk-secret-123456" and back.model().coords == {"qwen4-max": "pixel"} and "sk-" not in repr(back)


def test_a_key_from_another_account_is_asked_for_again(tmp_path):
    s = Settings(vendor="qwen")
    s.vendors["qwen"] = VendorChoice(key="sk-1")
    Store(tmp_path, Box("me")).save(s)
    store = Store(tmp_path, Box("you"))
    assert store.load().vendors["qwen"].key == "" and "重新填" in store.note


def test_without_encryption_the_key_stays_off_the_disk(tmp_path):
    s = Settings(vendor="kimi")
    s.vendors["kimi"] = VendorChoice(key="sk-1", model="kimi-k3.2-flash")
    store = Store(tmp_path)  # Linux: nothing to encrypt with
    store.save(s)
    assert "sk-1" not in (tmp_path / "suisheng.json").read_text() and store.load().vendors["kimi"].model == "kimi-k3.2-flash"


@pytest.mark.parametrize("text", ["", "{", "[]", "null", '"x"'])
def test_a_broken_file_is_put_aside(tmp_path, text):
    (tmp_path / "suisheng.json").write_text(text)
    store = Store(tmp_path, Box())
    assert store.load() == Settings() and "默认设置" in store.note
    assert (tmp_path / "suisheng.bad").read_text() == text and store.load() == Settings() and not store.note


def test_wrong_values_fall_back_one_by_one(tmp_path):
    (tmp_path / "suisheng.json").write_text(json.dumps({
        "vendor": "nobody", "mode": "wild", "confirm": 7, "hotkey": "a", "speed": 99, "folders": "桌面", "blocked": ["x", 3], "bar_pos": ["1", 2], "speak": "yes",
        "search": "必应", "recognizer": "sensevoice-small", "think": 3, "chats": {"qq.exe": 1, "tim.exe": "allow"}, "vendors": {"qwen": {"model": 5, "key": 9}, "x": {}, "kimi": "?"}, "new_in_the_future": 1}))
    s = Store(tmp_path, Box()).load()
    assert (s.vendor, s.mode, s.confirm, s.hotkey, s.speed, s.folders, s.blocked, s.bar_pos) == ("", "drive", "smart", "ctrl+space", 2.0, ["桌面", "下载", "文档"], ["x"], [2])
    assert (s.recognizer, s.think) == ("auto", "auto")  # the recognizer had another name until 0.4
    assert s.speak is True and s.search == "必应" and s.chats == {"tim.exe": "allow"} and list(s.vendors) == ["qwen"] and s.model() is None


# ------------------------------------------------------------------ listening
class Ear:
    """A listener with a scripted recognizer. One letter of the script is one frame: V voice, . silence."""

    def __init__(self, *words, slow=(), complete=lambda t: False, spoken=lambda: "", level=3000):
        self.words, self.asked, self.log, self.slow, self.level = list(words), [], [], list(slow), level
        self.lis = Listener(lambda win: 0.9 if win[:2] != b"\0\0" else 0.05, self.recognize, started=lambda: self.log.append("start"), heard=lambda t: self.log.append(f"~{t}"),
                            sentence=lambda t: self.log.append(t), noise=lambda: self.log.append("noise"), complete=complete, spoken=spoken)

    async def recognize(self, pcm):
        self.asked.append(len(pcm) // FRAME)
        word = self.words.pop(0) if len(self.words) > 1 else self.words[0]
        for _ in range(self.slow.pop(0) if self.slow else 0):
            await asyncio.sleep(0)
        if isinstance(word, Exception):
            raise word
        return word

    async def play(self, script):
        for ch in re.sub(r"(\S)(\d+)", lambda m: m[1] * int(m[2]), script).replace(" ", ""):
            self.lis.feed(struct.pack("<h", self.level) * (FRAME // 2) if ch == "V" else b"\0" * FRAME)
            for _ in range(3):
                await asyncio.sleep(0)
        for _ in range(500):
            await asyncio.sleep(0)

    @property
    def final(self):
        return [x for x in self.log if not x.startswith("~") and x != "start"]


def listen(ear, script):
    asyncio.run(ear.play(script))
    return ear


def frames(ms):
    return -(-ms // FRAME_MS)


def test_a_sentence_ends_after_half_a_second_and_needs_no_second_look():
    ear = listen(Ear("打开记事本"), f".20 V8 .{frames(480) - 1}")
    assert ear.final == [] and ear.log[0] == "start"
    ear = listen(Ear("打开记事本"), f".20 V8 .{frames(480)}")
    assert ear.final == ["打开记事本"] and len(ear.asked) == 1  # recognized during the pause


def test_a_complete_command_counts_after_a_fifth_of_a_second():
    ear = listen(Ear("停", complete=lambda t: t == "停"), f".20 V8 .{frames(192) + 1}")
    assert ear.final == ["停"]


def test_an_unfinished_sentence_gets_more_time():
    ear = listen(Ear("打开微信然后", "打开微信然后给张三发消息"), ".20 V8 .25 V20 .20")
    assert ear.final == ["打开微信然后给张三发消息"]


def test_the_beginning_is_kept_and_a_click_is_not_speech():
    ear = listen(Ear("你好世界"), ".20 V2 .20")
    assert ear.log == []
    ear = listen(Ear("你好世界"), ".20 V8 .20")
    assert ear.asked == [8 + 5 + frames(192)]  # with the moment before the voice was certain


def test_words_appear_while_speaking():
    ear = listen(Ear("音量", "音量调到", "音量调到三十"), ".20 V40 .20")
    assert ear.log[1:4] == ["~音量", "~音量调到", "~音量调到三十"] and ear.final == ["音量调到三十"]


def test_noise_is_dropped_and_reported():
    for word in ("嗯。", "", "The.", "그.", "。"):
        assert listen(Ear(word), f".20 V8 .{frames(192) + 1}").final == ["noise"]  # a waiting task goes on soon


def test_sentences_keep_their_order_when_recognition_is_slow():
    ear = listen(Ear("第一句话", "第二句话", slow=(300, 0)), ".20 V6 .16 V6 .16")
    assert ear.final == ["第一句话", "第二句话"]


def test_a_failing_recognizer_does_not_end_the_listening():
    ear = listen(Ear(RuntimeError("x"), "好了可以"), ".20 V6 .20 V6 .20")
    assert ear.final == ["noise", "好了可以"]


def test_hold_to_talk_ends_only_with_the_key():
    async def go():
        ear = Ear("先想一想再说")
        ear.lis.held = True
        await ear.play(".10 V10 .60 V5 .60")
        assert ear.final == []
        ear.lis.finish()
        await ear.play("")
        assert ear.final == ["先想一想再说"]

    asyncio.run(go())


def test_own_voice_is_not_an_instruction():
    speaking = lambda: "已经把音量调到百分之三十了"
    assert listen(Ear("把音量调到百分之三十", spoken=speaking), ".20 V20 .20").final == ["noise"]
    assert listen(Ear("别说了关掉", spoken=speaking), ".20 V20 .20").final == ["别说了关掉"]
    assert listen(Ear("别说了关掉", spoken=speaking, level=300), ".20 V20 .20").log == []  # only the user is that close to the microphone


def test_a_quiet_microphone_still_works():
    assert listen(Ear("打开记事本", level=150), ".60 V12 .20").final == ["打开记事本"]


def test_reset_forgets_an_unfinished_sentence():
    async def go():
        ear = Ear("打开")
        await ear.play(".10 V10")
        ear.lis.reset()
        await ear.play(".40")
        assert ear.final == ["noise"] and not ear.lis.in_speech and ear.lis.quiet_ms == 40 * FRAME_MS

    asyncio.run(go())


def test_words_and_noises():
    assert fix_words("给张珊发消息", ["张山", "张三"]) == "给张山发消息"
    assert fix_words("发给欧阳林林", ["欧阳玲玲"]) == "发给欧阳玲玲" and fix_words("随身带着", ["随声"]) == "随身带着"
    assert fix_words("打开随声", ["随声"]) == "打开随声" and fix_words("abc", ["", "x", "随声"]) == "abc"
    assert is_noise("嗯嗯。") and is_noise("ไทย") and not is_noise("停") and not is_noise("好") and not is_noise("no") and not is_noise("OK")
    assert goes_on("打开微信，然后") and goes_on("帮我把") and not goes_on("打开微信")
    assert is_echo("音量调到百分之三十", "好的，音量调到百分之三十") and not is_echo("停", "已停下") and not is_echo("打开微信", "音量调到百分之三十") and not is_echo("", "x")


def test_resampling_keeps_the_length_and_the_tone():
    import numpy as np

    for rate in (48000, 44100, 24000, 8000):
        t = np.arange(rate) / rate
        tone, convert = (np.sin(2 * np.pi * 440 * t) * 9000).astype(np.int16), Resampler(rate)
        out = np.frombuffer(b"".join(convert(tone[i : i + rate * 32 // 1000].tobytes()) for i in range(0, rate, rate * 32 // 1000)), np.int16)
        assert abs(len(out) - 16000) <= 2
        spectrum = np.abs(np.fft.rfft(out[200:-200] * np.hanning(len(out) - 400)))
        spectrum[: 440 + 40][spectrum[: 440 + 40].argmax() - 6 : spectrum[: 440 + 40].argmax() + 7], peak = 0, spectrum.max()
        assert 8500 < np.abs(out[200:]).max() < 9300 and spectrum.max() < peak / (300 if rate > 16000 else 100), rate  # one tone, and no clicks where two blocks meet
        high = Resampler(rate)((np.sin(2 * np.pi * (rate / 2 - 4000) * t) * 9000).astype(np.int16).tobytes())
        assert rate < 40000 or np.abs(np.frombuffer(high, np.int16)[200:]).max() < 100  # what does not fit must not come back as another tone


# ------------------------------------------------------------------ the device
class Sd:
    """Stands for `sounddevice`."""

    class WasapiSettings:
        def __init__(self, auto_convert=False):
            self.auto = auto_convert

    def __init__(self, works=lambda **kw: True, devices=2):
        self.works, self.tried, self.open = works, [], 0
        self.devs = [{"name": "话筒 (USB)", "max_input_channels": 1, "hostapi": h, "default_samplerate": 48000.0} for h in range(devices)] + [{"name": "音箱", "max_input_channels": 0, "hostapi": 0, "default_samplerate": 48000.0}]

    def query_devices(self): return self.devs
    def query_hostapis(self): return [{"name": "MME", "default_input_device": 0}, {"name": "Windows WASAPI", "default_input_device": 1}]

    def RawInputStream(self, **kw):  # noqa: N802
        sd = self
        self.tried.append((kw["device"], kw["samplerate"], bool(kw["extra_settings"])))
        if not self.works(**kw):
            raise OSError("no")

        class Stream:
            def start(self):
                sd.open += 1
                sd.block = kw["callback"]

            def abort(self):
                sd.open -= 1

            def close(self): ...

        return Stream()


def test_the_microphone_is_held_only_while_listening():
    got = []
    sd = Sd()
    mic = Microphone(got.append, sd=sd)
    assert mic.devices() == ["话筒 (USB)"]
    mic.open()
    mic.open()
    assert sd.open == 1 and sd.tried == [(1, 16000, True)] and mic.is_open
    sd.block(b"\1\0" * 512, 512, None, None)
    mic.close()
    mic.close()
    assert sd.open == 0 and not mic.is_open and got == [b"\1\0" * 512]


def test_other_ways_are_tried_and_failure_is_explained():
    got = []
    sd = Sd(works=lambda **kw: kw["samplerate"] == 48000 and kw["device"] is None)
    mic = Microphone(got.append, sd=sd)
    mic.open()
    sd.block(b"\1\0" * 1536, 1536, None, None)
    assert len(got[0]) == 1024 and sd.tried[-1] == (None, 48000, False)
    with pytest.raises(MicError, match="隐私设置"):
        Microphone(got.append, sd=Sd(works=lambda **kw: False)).open()
    with pytest.raises(MicError, match="没有找到"):
        Microphone(got.append, sd=Sd(devices=0)).open()


# ------------------------------------------------------------------ reading aloud, log
class Sapi:
    def __init__(self, voices=(("Huihui", True),)):
        self.list, self.said, self.left, self.stopped = voices, [], 0, 0

    def voices(self): return [("David", False), *self.list]

    def start(self, text, voice, speed):
        if not self.list:
            raise LookupError("没有中文语音")
        self.said.append(text)
        self.left = 3

    def busy(self):
        self.left -= 1
        return self.left > 0

    def stop(self):
        self.stopped += 1


def until(check, timeout=4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if res := check():
            return res
        time.sleep(0.005)
    raise AssertionError("did not happen in time")


def test_speaking_can_be_cut_off_and_is_known_to_the_microphone():
    sapi, changes = Sapi(), []
    sp = Speaker(changed=changes.append, make=lambda: sapi)
    until(lambda: sp.voices)
    assert sp.voices == ["Huihui", "David"] and not sp.audible
    sp.say("**好了**，看 https://x.cn/a")
    until(lambda: sp.speaking)
    assert sp.audible == sapi.said[0] == "好了，看"
    until(lambda: not sp.speaking)
    assert sp.audible and changes == [True, False]  # the echo lasts a little longer
    until(lambda: not sp.audible)
    sapi.left = 0
    sp.say("很长的一段话")
    until(lambda: sp.speaking)
    sapi.left = 10_000
    sp.stop()
    until(lambda: sapi.stopped == 1 and not sp.speaking)
    sp.close()


def test_a_missing_voice_is_reported_once():
    told = []
    sp = Speaker(trouble=told.append, make=lambda: Sapi(voices=()))
    sp.say("你好")
    sp.say("你好")
    until(lambda: told)
    sp.close()
    assert told == ["没有中文语音"]


def test_the_log_has_no_secrets_and_does_not_grow_forever(tmp_path):
    assert clean("key sk-abcdefghijklmnop1234 card 6222 0212 3456 7890 128 mail a.b@c.com") == "[key] card [卡号] mail [邮箱]"
    log = LogFile(tmp_path / "logs" / "a.log", limit=2000)
    for i in range(100):
        print(f"line {i}", file=log)
    print("half", end="", file=log)
    assert sum(f.stat().st_size for f in (tmp_path / "logs").iterdir()) < 4200 and len(list((tmp_path / "logs").iterdir())) == 2
    assert re.match(r"\d\d-\d\d \d\d:\d\d:\d\d line 99\n$", (tmp_path / "logs" / "a.log").read_text().splitlines(True)[-1])


# ------------------------------------------------------------------ the engine
class Mic:
    def __init__(self): self.is_open, self.device, self.fails, self.on_audio, self.opened = False, "", None, None, 0

    def open(self):
        if self.fails:
            raise MicError(self.fails)
        self.is_open = True
        self.opened += 1

    def close(self): self.is_open = False
    def devices(self): return []


class Mouth:
    voices: list[str] = []

    def __init__(self): self.said, self.audible, self.stops = [], "", 0
    def say(self, text, voice="", speed=1.0): self.said.append(text)
    def stop(self): self.stops += 1
    def close(self): ...


class Keys:
    def set(self, combo): return True
    def close(self): ...


class Program:
    """An engine on a simulated desktop. `words` is what the recognizer will understand."""

    def __init__(self, tmp_path, monkeypatch, *replies, windows=None, settings=None, model=True, **kw):
        self.kit, self.events, self.words = Kit(*(windows or (form(),))), queue.Queue(), []
        self.seen = []
        self.model = Model(*replies, **kw)
        self.made = []

        def create(chosen, strong=False, shield=None, account=None):
            self.model.model = chosen.model or "默认"
            self.made.append(self.model.model)
            return self.model

        async def nothing(): ...

        self.model.aclose, self.model.warm_up = nothing, nothing
        monkeypatch.setattr(engine_module, "create_model", create)
        self.store = Store(tmp_path / "data", Box())
        s = settings or Settings()
        if model:
            s.vendor = "qwen"
            s.vendors["qwen"] = VendorChoice(key="sk-1", model="a")
        self.store.save(s)
        (tmp_path / "home").mkdir()
        self.system = System(self.kit, tmp_path / "home")
        self.mic, self.mouth = Mic(), Mouth()
        self.engine = Engine(lambda *e: self.events.put(e), store=self.store, build=self.build)
        self.engine.start()
        assert self.engine.wait_ready()

    def build(self, engine, shield):
        desk = self.kit.desk
        desk.shield, desk.own_windows, desk.on_event = shield, lambda: engine.windows, engine.desk_event
        return Parts(desk, self.system, None, recognize=self.recognize, score=lambda win: 0.9 if win[:2] != b"\0\0" else 0.05, microphone=self.mic, speaker=self.mouth, hotkey=Keys())

    async def recognize(self, pcm):
        return self.words[0]

    def do(self, fn, *args):
        return self.engine.call(fn, *args).result(5)

    def say(self, text, then=".20"):
        """Speak into the microphone."""
        self.words = [text]
        for ch in re.sub(r"(\S)(\d+)", lambda m: m[1] * int(m[2]), f"V10 {then}").replace(" ", ""):
            self.engine._audio_in(struct.pack("<h", 3000) * 512 if ch == "V" else b"\0" * FRAME)

    def wait(self, name, *args, timeout=8.0):
        """The next event with this name (and these first arguments)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                e = self.events.get(timeout=max(0.01, end - time.monotonic()))
            except queue.Empty:
                break
            self.seen.append(e)
            if e[0] == name and e[1 : 1 + len(args)] == args:
                return e
        raise AssertionError(f"no {name} {args} in {self.seen[-25:]}")

    def ended(self, title):
        """Wait for the end of this task: (state, note)."""
        while True:
            e = self.wait("task", title)
            if e[2] != "running":
                return e[2:]


@pytest.fixture
def program(tmp_path, monkeypatch):
    made = []

    def make(*a, **kw):
        made.append(Program(tmp_path, monkeypatch, *a, **kw))
        return made[-1]

    yield make
    for p in made:
        p.engine.close()
        assert not p.engine._thread.is_alive()


def test_typed_sentence_becomes_a_task_and_lands_in_the_history(program, tmp_path):
    p = program('fill {标题} "日报"\ndone "填好了"', usage={"in": 900, "out": 20, "cached": 0})
    p.do(p.engine.submit, "标题写日报")
    assert p.ended("标题写日报") == ("done", "填好了")
    assert p.kit.control("标题").text == "日报" and ("say", "填好了") in p.seen and p.mouth.said == []  # typed, so nothing is read aloud
    e = p.engine.history[0]
    assert (e.title, e.state, e.note, e.tokens["in"]) == ("标题写日报", "done", "填好了", 900) and e.steps[0][1] == "ok" and "model_ms" in e.ms
    saved = tmp_path / "data" / "history.json"
    until(saved.exists)
    again = Engine(lambda *e: None, store=Store(tmp_path / "data", Box()))
    again._load_history()
    assert again.history[0].title == "标题写日报"
    p.do(p.engine.clear_history)
    assert p.engine.history == [] and not saved.exists()


def test_spoken_sentence_is_shown_done_and_answered_aloud(program):
    p = program('done "标题是空的"')
    p.do(p.engine.toggle_mic)
    p.wait("mic", "on")
    p.say("标题里写了什么")
    p.wait("mic", "hearing")
    assert p.wait("heard", "标题里写了什么", True)
    assert p.ended("标题里写了什么")[0] == "done" and p.mouth.said == ["标题是空的"] and p.mic.is_open


def test_the_microphone_closes_by_itself_when_nothing_is_said(program):
    p = program()
    p.do(p.engine.toggle_mic)
    p.wait("mic", "on")
    for _ in range(engine_module.IDLE_MS // FRAME_MS + 2):
        p.engine._audio_in(b"\0" * FRAME)
    p.wait("mic", "off")
    assert not p.mic.is_open


def test_always_listening_stays_on(program):
    p = program(settings=Settings(listen="always"))
    p.do(p.engine.toggle_mic)
    for _ in range(engine_module.IDLE_MS // FRAME_MS * 2):
        p.engine._audio_in(b"\0" * FRAME)
    p.do(lambda: None)
    assert p.mic.is_open


@pytest.mark.parametrize("text, rest", [
    ("随声，打开微信", "打开微信"), ("随身打开微信", "打开微信"), ("随声总结一下这个网页", "总结一下这个网页"), ("随声。", ""), ("随声随声，几点了", "几点了"), ("水声，几点了", "几点了"), ("水声把音量调大", "把音量调大"),
    ("嘿，随声，静音", "静音"), ("黑随生，今天星期几？", "今天星期几？"), ("你好，随声", ""),
    ("谁生气了？", None), ("水声很大，听不清楚。", None), ("随身带伞了吗", None), ("随便打开一个", None), ("随生活习惯改变", None), ("随声附和", None), ("声音调大", None), ("学生们都放学了", None), ("", None),
])
def test_what_counts_as_its_name(text, rest):
    assert called(text) == rest


@pytest.mark.parametrize("heard, meant, known, word", [
    ("打开威信。", "打开微信", ["微信"], "微信"), ("给张山发消息说好", "给张珊发消息说好", [], "张珊"), ("给章三发消息", "给张三发消息", [], "张三"), ("打开丁丁", "打开钉钉", [], "钉钉"),
    ("明天开会", "后天开会", [], ""), ("把他删掉", "把它删掉", [], ""), ("打开微信", "关掉微信", ["微信"], ""), ("打开微信", "打开微信", ["微信"], ""),
])
def test_what_is_learned_from_a_correction(heard, meant, known, word):
    assert lesson(heard, meant, known) == word


def _quiet(p, ms):
    for _ in range(ms // FRAME_MS):
        p.engine._audio_in(b"\0" * FRAME)


@pytest.mark.parametrize("text, rest", [
    ("随手打开微信。", "打开微信。"), ("随时把音量调大一点。", "把音量调大一点。"), ("随上，音量调到三十，然后打开微信", "音量调到三十，然后打开微信"),
    ("黑随上今天星期几。", "今天星期几。"), ("随手把门关上。", None), ("随手关灯", None), ("随时都可以过来。", None), ("随手打开窗户通通风", None), ("随后打开微信", None), ("随便打开微信", None),
])
def test_a_near_miss_of_the_name_counts_only_with_a_known_order(program, text, rest):
    p = program(settings=Settings(listen="wake"))
    p.engine._for_us = False
    assert p.engine._meant(text) == rest


def test_only_the_name_wakes_it(program):
    p = program('done "好"', settings=Settings(listen="wake"))
    p.do(p.engine._open_mic)
    p.wait("mic", "standby")
    p.say("晚上吃什么")
    p.say("好的，你去打开门")
    _quiet(p, 640)
    p.do(lambda: None)
    assert not p.engine.history and p.mic.is_open and not any(e[0] == "heard" for e in p.events.queue)
    p.say("随声，把音量调到三十")
    assert p.wait("heard", "把音量调到三十", True) and p.ended("把音量调到三十")[0] == "done" and p.system.volume == 30
    p.say("音量调到四十")  # for a moment no name is needed
    assert p.ended("音量调到四十")[0] == "done"
    p.engine._awake_until = time.monotonic()
    _quiet(p, 64)
    p.wait("mic", "standby")
    p.say("音量调到五十")
    p.do(lambda: None)
    assert p.system.volume == 40


def test_the_name_alone_is_answered_with_a_sound(program, monkeypatch):
    rang = []
    p = program(settings=Settings(listen="wake"))
    p.engine.parts.chime = lambda: rang.append(1)
    p.do(p.engine._open_mic)
    p.say("随身。")
    p.wait("mic", "on")
    until(lambda: rang)
    p.say("静音")
    assert p.ended("静音")[0] == "done" and p.system.muted and len(p.engine.history) == 1


def test_talk_in_the_room_does_not_hold_up_a_task(program):
    p = program('fill {标题} "日报"\ndone "好"', "click {预览}", "click {预览}", delay=0.04, settings=Settings(listen="wake"))
    p.do(p.engine._open_mic)
    p.do(p.engine.submit, "把标题写成日报")
    p.wait("state", "thinking")
    p.say("你看这个电视剧")
    assert p.ended("把标题写成日报")[0] == "done" and len(p.model.requests) == 1
    p.do(p.engine.submit, "一直点预览直到出现结果")
    p.engine._awake_until = 0.0
    p.wait("state", "thinking")
    p.say("停")  # this always works
    assert p.ended("一直点预览直到出现结果")[0] == "stopped"


def test_the_key_wakes_it_and_a_dead_microphone_is_opened_again(program, monkeypatch):
    p = program(settings=Settings(listen="wake"))
    until(lambda: p.mic.is_open)  # by itself, soon after the start
    p.do(p.engine._key_down)
    p.do(p.engine._key_up, 0.1)
    p.wait("mic", "on")
    assert not p.engine.dozing
    p.do(p.engine.toggle_mic)
    assert p.engine.dozing and p.mic.is_open
    n = p.mic.opened
    monkeypatch.setattr(engine_module, "DEAD_S", 0.1)
    until(lambda: p.mic.opened > n)
    p.do(p.engine._to_the_program, "关闭麦克风")
    time.sleep(2.1)
    assert not p.mic.is_open
    p.do(p.engine.apply, Settings(listen="short", vendor="qwen", vendors={"qwen": VendorChoice(key="sk-1", model="a")}))
    assert not p.mic.is_open and not p.engine.dozing


def test_a_breath_in_the_middle_of_a_sentence_does_not_split_it(program):
    p = program('fill {标题} "不该写"', 'fill {标题} "日报"\ndone "写好了"', delay=0.05)
    p.do(p.engine.toggle_mic)
    p.say("帮我看看这个表单")
    p.wait("state", "thinking")
    p.say("把标题写成日报")
    assert p.wait("retitle", "帮我看看这个表单，把标题写成日报") and p.ended("帮我看看这个表单，把标题写成日报") == ("done", "写好了")
    assert p.kit.control("标题").text == "日报" and "用户的目标：帮我看看这个表单，把标题写成日报" in p.model.requests[-1].goal
    assert [e.title for e in p.engine.history] == ["帮我看看这个表单，把标题写成日报"]


def test_later_words_are_a_remark_and_no_part_of_the_sentence(program):
    p = program('fill {标题} "日报"', 'done "好"', 'done "好"', delay=0.05)
    p.do(p.engine.toggle_mic)
    p.say("把标题写成日报然后检查一下")
    p.wait("state", "thinking")
    p.engine._ended -= 5
    p.say("右边那个不用管")
    assert p.ended("把标题写成日报然后检查一下")[0] == "done"
    assert any("右边那个不用管" in r.now for r in p.model.requests) and not any("右边" in r.goal for r in p.model.requests)


def test_a_corrected_sentence_replaces_the_wrong_one_and_is_learned(program):
    p = program('click {预览}', 'done "找到了"', 'done "好"', delay=0.2)
    p.do(p.engine.toggle_mic)
    p.say("找一下张山的合同")
    p.wait("state", "thinking")
    p.do(p.engine.correct, "找一下张山的合同", "找一下张珊的合同")
    assert p.wait("learned", "张珊") and p.ended("找一下张山的合同")[0] == "stopped" and p.ended("找一下张珊的合同")[0] == "done"
    p.say("给张山打个分")
    assert p.wait("heard", "给张珊打个分", True)
    until(lambda: p.store.load().words == ["张珊"])


def test_once_more(program):
    p = program('done "一"', 'done "二"')
    p.do(p.engine.submit, "再来一次")  # nothing yet: a sentence like any other
    p.ended("再来一次")
    p.do(p.engine.submit, "看看标题")
    p.ended("看看标题")
    p.system.volume = 10
    p.do(p.engine.submit, "音量调到三十")
    p.ended("音量调到三十")
    p.system.volume = 10
    p.do(p.engine.submit, "再做一次吧")
    assert p.ended("音量调到三十")[0] == "done" and p.system.volume == 30


def test_tap_switches_and_hold_talks(program):
    p = program('done "好"', 'done "好"')
    p.do(p.engine._key_down)
    p.do(p.engine._key_up, 0.1)
    assert p.mic.is_open  # tap: stays on
    p.do(p.engine._key_down)
    p.do(p.engine._key_up, 0.1)
    assert not p.mic.is_open  # tap again: off
    p.do(p.engine._key_down)
    p.say("看看标题", then=".40")  # a long pause does not end it
    p.do(lambda: None)
    assert not p.engine.pilot.busy
    p.do(p.engine._key_up, 2.0)
    assert not p.mic.is_open and p.ended("看看标题")[0] == "done"


def test_a_microphone_problem_is_explained(program):
    p = program()
    p.mic.fails = "没有找到麦克风"
    p.do(p.engine.toggle_mic)
    p.wait("notice", "没有找到麦克风", "warn")
    p.wait("mic", "off")


def test_speaking_during_a_task_steers_it(program):
    p = program('click {预览}\nclick {保存}', lambda r: 'done "换好了"', delay=0.03)
    p.do(p.engine.toggle_mic)
    p.do(p.engine.submit, "点预览再点保存，然后告诉我结果")
    p.wait("state", "thinking")
    p.say("别点那个，换右边那个标签页")
    p.wait("added", "别点那个，换右边那个标签页", "correct")
    assert p.ended("点预览再点保存，然后告诉我结果")[0] == "done"
    last = p.model.requests[-1]
    assert last.now.index("别点那个，换右边那个标签页") < last.now.index("【当前窗口】") and "点预览再点保存" in last.goal


def test_a_misheard_answer_leaves_the_question_open(program):
    p = program("click {发送}", 'done "好"', 'done "好"', windows=(Window(30, "表单", "form.exe", (100, 100, 900, 700), [Control("button", "发送", (200, 200, 300, 230), patterns={"invoke"})]),))
    p.do(p.engine.toggle_mic)
    p.do(p.engine.submit, "发出去")
    p.wait("card")
    p.say("棒球")
    p.wait("notice", "没有听清。可以说“允许”，或者点按钮")
    assert p.engine._cards and len(p.model.requests) == 1
    p.say("以后都不问")
    assert p.ended("发出去")[0] == "done" and p.kit.control("发送").silent == 1
    assert p.engine.settings.no_ask == ["send|form.exe"] and p.engine.gate.is_free("send", "form.exe")
    until(lambda: p.store.load().no_ask == ["send|form.exe"])


def test_noise_during_a_task_lets_it_go_on(program):
    p = program('fill {标题} "日报"\ndone "好"', delay=0.02)
    p.do(p.engine.toggle_mic)
    p.do(p.engine.submit, "把标题写成日报")
    p.wait("state", "thinking")
    p.say("嗯。")
    assert p.ended("把标题写成日报")[0] == "done" and len(p.model.requests) == 1


def test_stop_said_aloud_and_escape_stop_the_task(program):
    p = program('click {预览}', 'click {预览}', delay=0.2)
    p.do(p.engine.toggle_mic)
    p.do(p.engine.submit, "反复点预览直到出现结果")
    p.wait("state", "thinking")
    p.say("停")
    assert p.ended("反复点预览直到出现结果")[0] == "stopped"
    p.do(p.engine.submit, "再来一遍刚才那个")
    p.wait("state", "thinking")
    p.kit.desk.monitor.key_pressed(0x1B)
    assert p.ended("再来一遍刚才那个") == ("stopped", "按 Esc 停下了")


def test_cards_are_answered_by_button_or_by_word(program):
    p = program('click {提交}', 'done "好"', 'click {提交}', 'done "好"', 'click {提交}', 'fail "你不同意"')
    p.kit.control("保存").name = "提交"
    p.do(p.engine.submit, "帮我提交这个表单")
    cid, card = p.wait("card")[1:]
    assert card.kind == "confirm" and "提交" in card.detail
    p.engine.call(p.engine.answer, cid, "yes")
    p.wait("card_gone", cid)
    p.ended("帮我提交这个表单")
    p.do(p.engine.submit, "再帮我提交这个表单")
    cid, _ = p.wait("card")[1:]
    p.do(p.engine.submit, "好的，谢谢")
    p.wait("card_gone", cid)
    p.ended("再帮我提交这个表单")
    p.do(p.engine.submit, "第三次提交这个表单")
    cid, _ = p.wait("card")[1:]
    p.do(p.engine.submit, "不行")
    p.wait("card_gone", cid)
    p.ended("第三次提交这个表单")
    assert p.kit.control("提交").silent == 2 and ("step", "点击“提交”", "failed", None) in p.seen


def test_a_word_is_not_enough_for_a_command(program):
    p = program('run_shell "Get-Date" "看时间"\ndone "好"')
    p.do(p.engine.submit, "用命令看一下现在几点")
    cid, card = p.wait("card")[1:]
    assert card.button_only
    p.do(p.engine.submit, "可以")
    p.wait("notice", "这一步要用鼠标点按钮才算数")
    assert cid in p.engine._cards
    p.do(p.engine.submit, "不行")
    p.wait("card_gone", cid)


def test_another_sentence_replaces_an_open_question(program):
    p = program('click {提交}', 'done "没有提交"')
    p.kit.control("保存").name = "提交"
    p.do(p.engine.submit, "帮我提交这个表单")
    cid, _ = p.wait("card")[1:]
    p.do(p.engine.submit, "先看看标题写了没有")
    p.wait("card_gone", cid)
    assert p.ended("帮我提交这个表单")[0] == "done" and "先看看标题写了没有" in p.model.requests[-1].now


def test_options_in_words():
    from skydive_agent.agent.pilot import Card

    f = lambda text, **kw: Engine._spoken_option(None, Card(**{"kind": "confirm", "title": "", **kw}), text)
    plan = {"kind": "plan", "options": (("all", "全部执行"), ("each", "逐步确认"), ("no", "取消"))}
    chat = {"kind": "privacy", "options": (("task", "这次可以"), ("always", "以后都可以"), ("no", "不可以"))}
    pick = {"kind": "pick", "options": (("0", "桌面/报告.docx"), ("1", "下载/报告.pdf"), ("no", "都不是"))}
    assert [f(t) for t in ("好", "可以", "嗯对", "发吧", "OK", "不", "别发", "拒绝")] == ["yes"] * 5 + ["no"] * 3
    assert [f(t) for t in ("停", "取消", "好像不对", "把标题改一下", "嗯")] == [None] * 5
    assert [f(t, **plan) for t in ("全部执行", "逐步确认。", "取消", "好的", "不要")] == ["all", "each", "no", "all", "no"]
    assert [f(t, **chat) for t in ("可以", "以后都可以", "不可以")] == ["task", "always", "no"]
    assert [f(t, **pick) for t in ("第二个", "1号", "都不是", "好", "第三个", "pdf")] == ["1", "0", "no", None, None, "1"]


def test_modes_and_windows_can_be_asked_for(program, tmp_path):
    p = program()
    p.do(p.engine.submit, "切换到画圈引导模式")
    p.wait("notice", "现在是“画圈引导”模式")
    assert p.engine.pilot.settings.mode == "guide" and Store(tmp_path / "data", Box()).load().mode == "guide"
    p.do(p.engine.submit, "接管模式")
    assert p.engine.pilot.settings.mode == "drive"
    p.do(p.engine.submit, "打开随声的设置")
    p.wait("open", "settings")
    p.do(p.engine.submit, "看看发了什么")
    p.wait("open", "sent")
    for text in ("计划", "打开计划", "引导一下客户", "安静的歌"):
        assert not p.do(p.engine._to_the_program, text)


def test_without_a_model_shortcuts_work_and_the_rest_explains_itself(program):
    p = program(model=False)
    p.do(p.engine.submit, "音量调到30%")
    assert p.ended("音量调到30%")[0] == "done" and p.system.volume == 30
    p.do(p.engine.submit, "点一下公开")
    assert p.ended("点一下公开")[0] == "done" and p.kit.control("公开").checked
    p.do(p.engine.toggle_mic)
    p.do(p.engine.submit, "帮我整理一下这个表单")
    assert p.wait("setup")[1].startswith("还没有选择模型")
    assert p.ended("帮我整理一下这个表单")[0] == "failed"


def test_a_new_model_waits_for_the_end_of_the_task(program):
    p = program('click {预览}\ndone "好"', 'done "好"', delay=0.02)
    p.do(p.engine.submit, "打开预览看看有什么")
    p.wait("state", "thinking")
    s = p.engine.store.load()
    s.vendors["qwen"].model = "b"
    p.do(p.engine.apply, s)
    p.wait("notice", "做完现在的任务就换成新模型")
    assert "b" not in p.made
    p.ended("打开预览看看有什么")
    until(lambda: "b" in p.made)
    assert p.engine.store.load().vendors["qwen"].model == "b"


def test_changed_settings_take_effect_at_once(program):
    p = program()
    s = p.engine.store.load()
    s.confirm, s.blocked, s.intranet, s.mask_numbers, s.folders, s.search, s.words, s.token_limit, s.mode = "every", ["记账"], ["oa.corp.cn"], False, ["下载"], "必应", ["张三"], 5000, "plan"
    p.do(p.engine.apply, s)
    e = p.engine
    assert e.gate.level == "every" and e.shield.rules.kind("x.exe", "记账本") == "blocked" and e.gate.rules is e.shield.rules and e.pilot.gate.rules.kind("chrome.exe", "", "http://oa.corp.cn/") == "intranet"
    assert not e.shield.settings.mask_numbers and e.skills.files.allowed == ["下载"] and e.skills.settings.search == "必应" and e.listener.words == ["张三"]
    assert (e.pilot.settings.token_limit, e.pilot.settings.mode) == (5000, "plan")
    assert p.wait("settings")[1] == s


def test_allowing_a_chat_for_good_is_remembered(program):
    p = program('done "看到了"', windows=[wechat()])
    p.do(p.engine.submit, "最后一条消息说了什么")
    cid, card = p.wait("card")[1:]
    assert card.kind == "privacy"
    p.engine.call(p.engine.answer, cid, "always")
    p.ended("最后一条消息说了什么")
    if not any(e[0] == "settings" for e in p.seen):  # saved by another thread, before or after the task has ended
        p.wait("settings")
    assert p.engine.store.load().chats == {"weixin.exe": "allow"}


def test_typed_text_goes_to_the_window_behind(program):
    from fake_desktop import Window

    p = program('fill {标题} "日报"\ndone "好"')
    p.kit.d.popup(Window(99, "随声", "pythonw.exe", (700, 900, 1200, 960), []))
    p.engine.windows = frozenset({99})
    p.do(p.engine.submit, "标题写日报")
    assert p.ended("标题写日报")[0] == "done" and p.kit.d.foreground_hwnd() == 30 and p.kit.control("标题").text == "日报"


def test_a_model_error_is_told_and_the_engine_lives_on(program):
    p = program(ModelError("key 不对"), 'done "好"')
    p.do(p.engine.submit, "帮我看看这个表单")
    assert p.ended("帮我看看这个表单") == ("failed", "key 不对")
    p.do(p.engine.submit, "再看看这个表单")
    assert p.ended("再看看这个表单")[0] == "done"


def test_calls_report_their_errors(program):
    p = program()

    def bad():
        raise ValueError("x")

    with pytest.raises(ValueError):
        p.do(bad)
    assert threading.current_thread() is not p.engine._thread
    p.engine.close()
    with pytest.raises(RuntimeError):
        p.do(lambda: None)
