"""From the microphone to a sentence, on this computer only.

`Listener` finds where a sentence begins and ends. It has the words recognized as soon as the user
pauses, so a complete command ("停", "音量调到 30%") counts after a fifth of a second of silence,
while a sentence that may go on gets more time.
"""
from __future__ import annotations

import asyncio
import re
import threading
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

import numpy as np

from ..audio.vad import rms_dbfs
from ..skills.sound import as_order, pinyin, soft

RATE = 16000
FRAME = 1024  # bytes: 512 samples, 32 ms, what the speech detector wants
FRAME_MS = 32
_EDGE = "。，！？,.!?…~～、；;：: "
_NOISE = {"嗯", "嗯嗯", "啊", "呃", "额", "哦", "噢", "喔", "唉", "哎", "诶", "欸", "喂", "唔", "哈", "呵", "咳", "我", "그", "음", "어", "네", "うん", "ん", "あ", "はい",
          "uh", "um", "hm", "hmm", "mm", "ah", "oh", "yeah", "the", "you", "a", "i", "p", "so", "and", "it", "to", "is", "thank you", "bye"}
_READABLE = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")
_GOES_ON = re.compile(r"(?:在.{1,8}[上里中]|然后|接着|再|把|给|跟|和|在|到|用|从|对|向|说|写|叫|是|的|帮我|请|还有|以及|比如|就是|那个|这个|(?:搜索?|(?<!检)查|找)一下|搜索|输入|打开|and|to|the)$", re.I)


def is_noise(text: str) -> bool:
    """Sounds that the recognizer turns into a syllable or into letters of another language."""
    core = (text or "").strip(_EDGE)
    return not core or core.lower() in _NOISE or not _READABLE.search(core)


def goes_on(text: str) -> bool:
    """Does the sentence sound unfinished?"""
    return bool(_GOES_ON.search((text or "").rstrip(_EDGE)))


def fix_words(text: str, words: Iterable[str]) -> str:
    """Names the user listed win over other characters with the same sound."""
    for word in words:
        word = word.strip()
        want = pinyin(word)
        if len(word) < 2 or len(want) != len(word) or word in text:
            continue
        for i in range(len(text) - len(word) + 1):
            part = text[i : i + len(word)]
            have = pinyin(part) if all("\u4e00" <= c <= "\u9fff" for c in part) else ()
            # Two characters are often another real word (随身, 随声), so only the exact sound counts there.
            if have == want or (len(word) >= 3 and have and soft(have) == soft(want)):
                text = text[:i] + word + text[i + len(word) :]
                break
    return text


# Whoever speaks to the program begins with its name. The recognizer writes it in several ways that sound the same.
_HEY = r"^(?:(?:[嗨嘿黑海喂为唯诶哎唉爱非飞]|你好|hi|hey|hello)[，,。 ]*)?"
_CALL = re.compile(_HEY + r"([\u4e00-\u9fff]{2})(?:[，,。！!？?、 ]*([\u4e00-\u9fff]{2})(?=[，,。！!？?、 ]|$))?", re.I)
_ORDER = re.compile(r"^(?:请|帮|给|把|将|打开|关|开|启动|退出|切|换|输入|点|按|双击|搜|查|找|看|听|读|说|写|放|播|暂停|继续|停|取消|再|音量|亮度|屏幕|静音|声音|截|锁|最[大小]|全选|复制|粘贴|撤销|保存|新建|删|发|运行|显示|隐藏|回到?|上一|下一|往|向|调|现在|今天|明天|几点|你|我|总结|翻译|整理|告诉|记|算|提醒|用|去|下载|安装|检查|更新|填|选|移|排|改|做|来)")
_AFTER_SHENG = "活日产态病长命育意存气成物动肖词字人理"  # 生活, 生日, …: the second character belongs to these, not to the name


def called(text: str) -> str | None:
    """What was said after "随声"; "" when that was all, None when nobody has called."""
    s = (text or "").strip()
    m = _CALL.match(s)
    if m is None or soft(first := pinyin(m.group(1))) != _NAME:
        return None
    twice = m.group(2) is not None and soft(pinyin(m.group(2))) == _NAME
    rest = s[m.end() if twice else m.end(1) :]
    if not twice and rest and rest[0] not in "，,。！!？?、 ":  # "谁生气了", "水声很大", "随身带伞": other words that begin in a similar way
        if rest[0] in _AFTER_SHENG and m.group(1) != "随声" or rest.startswith("附和") or first != ("sui", "sheng") and not _ORDER.match(rest):
            return None
    rest = rest.lstrip("，,。！!？?、 ")
    return rest if rest.strip(_EDGE) else ""


def nearly_called(text: str) -> str:
    """What was said after "随手", "随时" and the like, which "随声" is taken for now and then. It counts only when it is an order this program knows."""
    m = re.match(_HEY + r"随([\u4e00-\u9fff])[，,。 ]*(.{2,})$", (text or "").strip(), re.I)
    return m.group(2) if m and pinyin(m.group(1))[0].startswith("sh") else ""


_NAME = soft(pinyin("随声"))
_SURNAMES = frozenset("王李张刘陈杨黄赵吴周徐孙马朱胡郭何林高罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤温康施文牛樊葛邢安齐易乔伍庞颜倪庄聂章鲁岳翟殷詹申欧耿关兰焦俞左柳甘祝包宁尚符舒阮柯纪梅童凌毕单季裴霍涂成苗谷盛曲翁冉骆蓝路游辛靳管柴蒙鲍华喻祁蒲房滕屈饶解牟艾尤阳时穆农司卓古吉缪简车项连芦麦褚娄窦戚岑景党宫费卜冷晏席卫米柏宗瞿桂全佟应臧闵苟邬边卞姬师和仇栾隋商刁沙荣巫寇桑郎甄丛仲虞敖巩明佘池查麻苑迟邝")


def lesson(heard: str, meant: str, known: Iterable[str] = ()) -> str:
    """The user has corrected a misheard sentence. The word to remember, "" when there is nothing that would help the next time."""
    a, b = heard.strip(_EDGE), meant.strip(_EDGE)
    changes = [op for op in SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op[0] != "equal"]
    if len(changes) != 1 or changes[0][0] != "replace":
        return ""
    _, i, j, k, n = changes[0]
    new = b[k:n]
    if j - i != n - k or not all("\u4e00" <= c <= "\u9fff" for c in a[i:j] + new):
        return ""
    words = [w for w in sorted(known, key=len, reverse=True) if len(w) >= 2 and any(m.start() <= k and m.end() >= n for m in re.finditer(re.escape(w), b))]
    before, after = b[max(0, k - 1) : k], b[n : n + 1]
    if before in _SURNAMES and len(new) <= 2:
        words.append(before + new)
    if len(new) >= 2:
        words.append(new)
    elif new in _SURNAMES and "\u4e00" <= after <= "\u9fff":
        words.append(new + after)
    return next((w for w in words if fix_words(a, [w]) == b), "")  # it has to lead to exactly what the user wrote


def is_echo(heard: str, spoken: str) -> bool:
    """Is this our own voice, coming back through the microphone?"""
    a, b = pinyin(heard), pinyin(spoken)
    if not a or not b:
        return False
    blocks = SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    # One syllable in common says nothing: "停" must work while "已停下" is being read out.
    return sum(m.size for m in blocks if m.size >= 2 and len("".join(a[m.a : m.a + m.size])) >= 4) >= 0.7 * len(a)


@dataclass
class Timing:
    start_ms: int = 96  # speech that counts as a beginning
    look_ms: int = 192  # a pause this long starts the recognition
    end_ms: int = 480  # and this one ends the sentence
    unfinished_ms: int = 1100  # unless it sounds as if more is coming
    careful_ms: int = 288  # a pause this long starts the careful recognition
    waiting_ms: int = 4000  # while that goes on, the user may simply go on speaking
    partial_ms: int = 420  # the words so far, for the caption
    lead_ms: int = 256  # kept from before the beginning
    max_ms: int = 30_000


@dataclass
class _Utterance:
    audio: bytearray
    echo_of: str = ""  # what SuiSheng itself was saying at the time
    voiced_to: int = 0  # length of the audio up to the last voiced frame
    silence_ms: int = 0
    known: tuple[int, str] = (0, "")  # audio length that was recognized, and the words
    job: asyncio.Task[None] | None = None
    job_to: int = 0
    fine: asyncio.Task[str] | None = None  # the careful look at the same words
    fine_to: int = 0


class Listener:
    """Feed it 16 kHz mono PCM from the event loop. Everything it reports comes back there too."""

    def __init__(self, score: Callable[[bytes], float], recognize: Callable[[bytes], Awaitable[str]], *,
                 started: Callable[[], None] = lambda: None, heard: Callable[[str], None] = lambda text: None,
                 sentence: Callable[[str], None] = lambda text: None, noise: Callable[[], None] = lambda: None,
                 complete: Callable[[str], bool] = lambda text: False, spoken: Callable[[], str] = lambda: "",
                 forget: Callable[[], None] = lambda: None, careful: Callable[[bytes, str], Awaitable[str]] | None = None,
                 literal: Callable[[], bool] = lambda: False, timing: Timing | None = None) -> None:
        self._careful, self._literal = careful, literal  # careful: a slower recognizer that has the last word; literal: the words are to be written down
        self._score, self._recognize, self._forget = score, recognize, forget
        self._started, self._heard, self._sentence, self._noise = started, heard, sentence, noise
        self._complete, self._spoken = complete, spoken
        self.t = timing or Timing()
        self.words: list[str] = []
        self.also = ""  # what the quick recognizer made of the sentence that is being reported, when it sounds different
        self.held = False  # the key is down: only the user ends the sentence
        self.calm = False  # waiting for the name only: a look at the beginning is enough
        self.level = -90.0  # loudness of the last frame, for the meter
        self.quiet_ms = 0  # since anything was said
        self._rest = b""
        self._floor = -62.0
        self._voiced_ms = 0
        self._lead: deque[bytes] = deque(maxlen=max(1, self.t.lead_ms // FRAME_MS))
        self._u: _Utterance | None = None
        self._tail: asyncio.Task[None] | None = None

    @property
    def in_speech(self) -> bool:
        return self._u is not None

    def reset(self) -> None:
        """Forget what was not finished."""
        u, self._u = self._u, None
        self._lead.clear()
        self._rest, self.quiet_ms, self.level, self._voiced_ms = b"", 0, -90.0, 0
        self._forget()
        if u is not None:
            for job in (u.job, u.fine):
                if job is not None:
                    job.cancel()
            self._noise()

    def feed(self, pcm: bytes) -> None:
        data = self._rest + pcm
        end = len(data) - len(data) % FRAME
        self._rest = data[end:]
        for i in range(0, end, FRAME):
            self._frame(data[i : i + FRAME])

    def _voice_in(self, win: bytes, spoken: str) -> bool:
        self.level = db = rms_dbfs(win)
        prob = self._score(win)
        # Quiet microphones are common, so "loud enough" is relative to the room.
        need = max(-54.0, min(self._floor + 7.0, -38.0))
        if spoken:
            need = max(need + 9.0, -30.0)
        if prob < 0.2:
            self._floor += (max(db, -80.0) - self._floor) * (0.2 if db < self._floor else 0.02)
        return prob >= (0.35 if self._u is not None else 0.5) and db >= need

    def _frame(self, win: bytes) -> None:
        spoken, u = self._spoken(), self._u
        voiced = self._voice_in(win, spoken)
        if u is None:
            self._lead.append(win)
            self._voiced_ms = self._voiced_ms + FRAME_MS if voiced else 0
            self.quiet_ms += FRAME_MS
            if self._voiced_ms >= self.t.start_ms:
                audio = bytearray(b"".join(self._lead))
                self._u = _Utterance(audio, spoken, len(audio))
                self._lead.clear()
                self.quiet_ms = self._voiced_ms = 0
                self._started()
            return
        u.audio += win
        u.echo_of = u.echo_of or spoken
        u.silence_ms = 0 if voiced else u.silence_ms + FRAME_MS
        if voiced:
            u.voiced_to = len(u.audio)
        covered = u.known[0] >= u.voiced_to
        if (u.silence_ms >= self.t.look_ms and not covered) or (voiced and _ms(len(u.audio) - u.known[0]) >= self.t.partial_ms and not (self.calm and _ms(len(u.audio)) > 2600)):
            self._look(u)
        if self.held:
            return
        words = u.known[1]
        # A cough or our own echo is dropped at once, so that a waiting task goes on.
        clear = covered and u.silence_ms >= self.t.look_ms and (not self._real(u, words) or self._complete(words))
        if covered and not clear and u.silence_ms >= self.t.careful_ms:
            self._look_closely(u)
        fine = u.fine if u.fine is not None and u.fine_to >= u.voiced_to else None
        if fine is not None and not fine.done():
            limit = self.t.waiting_ms  # the answer is not there yet anyway
        else:
            limit = self.t.unfinished_ms if covered and goes_on(fine.result() if fine is not None and not fine.cancelled() else words) else self.t.end_ms
        if clear or u.silence_ms >= limit or _ms(len(u.audio)) >= self.t.max_ms:
            self.finish()

    def _look(self, u: _Utterance) -> None:
        """Recognize what there is so far, one at a time."""
        if u.job is None or u.job.done():
            u.job_to = len(u.audio)
            u.job = asyncio.ensure_future(self._read(u, bytes(u.audio)))

    def _look_closely(self, u: _Utterance) -> None:
        """Start the careful recognition, unless there is nothing to gain."""
        if self._careful is None or u.fine_to >= u.voiced_to or not self._real(u, u.known[1]) or self._complete(u.known[1]):
            return
        if u.fine is not None:
            u.fine.cancel()
        u.fine_to = len(u.audio)
        u.fine = asyncio.ensure_future(self._read_closely(u, bytes(u.audio), u.known[1]))

    async def _read_closely(self, u: _Utterance, pcm: bytes, quick: str) -> str:
        try:
            text = self._put_right(await self._careful(pcm, quick))  # type: ignore[misc]
        except Exception as exc:  # noqa: BLE001 - then the quick result counts
            print(f"[SuiSheng] Careful recognition failed: {type(exc).__name__}: {str(exc)[:160]}", flush=True)
            return quick
        return text if self._real(u, text) else quick

    def _put_right(self, text: str) -> str:
        text = fix_words(text.strip(), self.words)
        return text if self._literal() else as_order(text)

    async def _read(self, u: _Utterance, pcm: bytes) -> None:
        try:
            text = self._put_right(await self._recognize(pcm))
        except Exception as exc:  # noqa: BLE001 - one bad sentence must not end the listening
            print(f"[SuiSheng] Speech recognition failed: {type(exc).__name__}: {str(exc)[:160]}", flush=True)
            text = ""
        u.known = (len(pcm), text)
        if self._u is u and self._real(u, text):
            self._heard(text)

    @staticmethod
    def _real(u: _Utterance, text: str) -> bool:
        return not is_noise(text) and not (u.echo_of and is_echo(text, u.echo_of))

    def finish(self) -> None:
        """The sentence is over. Sentences are reported in the order they were said."""
        u, self._u = self._u, None
        if u is None:
            return
        self._forget()
        self.quiet_ms = 0
        self._tail = asyncio.ensure_future(self._report(self._tail, u))

    async def _report(self, before: asyncio.Task[None] | None, u: _Utterance) -> None:
        if before is not None and not before.done():
            await asyncio.wait({before})
        if u.job is not None and not u.job.done():
            if u.job_to >= u.voiced_to:
                await asyncio.wait({u.job})
            else:
                u.job.cancel()
        if u.known[0] < u.voiced_to:
            await self._read(u, bytes(u.audio))
        quick = text = u.known[1]
        if not self._real(u, quick):
            self._noise()
            return
        self._look_closely(u)
        if u.fine is not None and u.fine_to >= u.voiced_to:
            text = await u.fine
        self.also = quick if pinyin(quick) != pinyin(text) else ""
        self._sentence(text)


def _ms(length: int) -> int:
    return length * 1000 // (RATE * 2)


# ------------------------------------------------------------------ the device
class MicError(RuntimeError):
    """With a sentence for the user."""


class Resampler:
    """From the rate of the microphone to 16 kHz, block by block without a seam. High notes are taken out first, or they would fold into the speech."""

    TAPS = 63

    def __init__(self, src: int, dst: int = RATE) -> None:
        self.step = src / dst
        n = np.arange(self.TAPS) - (self.TAPS - 1) / 2
        cut = 0.46 * min(1.0, dst / src)
        h = 2 * cut * np.sinc(2 * cut * n) * np.hamming(self.TAPS)
        self._h = (h / h.sum()).astype(np.float32)
        self._tail = np.zeros(self.TAPS - 1, np.float32)
        self._last, self._at = 0.0, 1.0  # the last filtered sample, and where the next result lies after it

    def __call__(self, pcm: bytes) -> bytes:
        x = np.frombuffer(pcm, np.int16).astype(np.float32)
        if self.step == 1.0 or not len(x):
            return pcm
        x = np.concatenate((self._tail, x))
        self._tail = x[-(self.TAPS - 1) :]
        y = np.concatenate(([self._last], np.convolve(x, self._h, "valid")))
        at = np.arange(self._at, len(y) - 1 + 1e-9, self.step)
        out = np.interp(at, np.arange(len(y)), y)
        self._at, self._last = (at[-1] + self.step if len(at) else self._at) - (len(y) - 1), float(y[-1])
        return np.clip(np.rint(out), -32768, 32767).astype(np.int16).tobytes()


class Microphone:
    """Holds the device only while SuiSheng listens, so Windows shows the microphone sign only then."""

    BLOCK_MS = 32

    def __init__(self, on_audio: Callable[[bytes], None], device: str = "", *, sd: Any = None) -> None:
        self.on_audio, self.device, self._sd = on_audio, device, sd
        self._stream: Any = None
        self._lock = threading.Lock()

    @property
    def sd(self) -> Any:
        if self._sd is None:
            try:
                import sounddevice
            except (ImportError, OSError) as exc:
                raise MicError("声音组件没有装好，暂时不能用语音，可以先打字") from exc
            self._sd = sounddevice
        return self._sd

    def devices(self) -> list[str]:
        """Names of the microphones, each once."""
        try:
            apis = self.sd.query_hostapis()
            found = [d for d in self.sd.query_devices() if d["max_input_channels"] > 0]
        except (MicError, Exception):  # noqa: BLE001 - PortAudio raises its own types
            return []
        wasapi = [i for i, a in enumerate(apis) if "WASAPI" in a["name"]]
        found = [d for d in found if d["hostapi"] in wasapi] or found
        return list(dict.fromkeys(d["name"] for d in found))

    def _candidates(self) -> list[tuple[Any, int, Any]]:
        """(device, rate, extra settings), the fastest first. WASAPI reacts sooner than the Windows default."""
        sd, out = self.sd, []
        apis, devices = sd.query_hostapis(), sd.query_devices()
        for i, api in enumerate(apis):
            if "WASAPI" not in api["name"]:
                continue
            pick = next((n for n, d in enumerate(devices) if d["hostapi"] == i and d["max_input_channels"] > 0 and d["name"] == self.device), api["default_input_device"] if not self.device else -1)
            if pick >= 0:
                own = int(devices[pick]["default_samplerate"])
                try:
                    out.append((pick, RATE, sd.WasapiSettings(auto_convert=True)))
                except (AttributeError, TypeError):
                    pass
                out.append((pick, own, None))
        named = next((n for n, d in enumerate(devices) if d["max_input_channels"] > 0 and d["name"].startswith(self.device[:31])), None) if self.device else None
        return [*out, *((named, rate, None) for rate in (RATE, 48000, 44100)), *(((None, rate, None) for rate in (RATE, 48000, 44100)) if named is not None else ())]

    def open(self) -> None:
        with self._lock:
            if self._stream is not None:
                return
            try:
                if not any(d["max_input_channels"] > 0 for d in self.sd.query_devices()):
                    raise MicError("没有找到麦克风。插好后再按一次")
                tries = self._candidates()
            except MicError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise MicError("没有找到麦克风。插好后再按一次") from exc
            last: Exception | None = None
            for device, rate, extra in tries:
                stream = None
                try:
                    stream = self.sd.RawInputStream(samplerate=rate, blocksize=rate * self.BLOCK_MS // 1000, device=device, channels=1, dtype="int16",
                                                    latency="low", callback=self._callback(rate), extra_settings=extra)
                    stream.start()
                    self._stream = stream
                    return
                except Exception as exc:  # noqa: BLE001 - try the next way
                    last = exc
                    if stream is not None:
                        stream.close()
            print(f"[SuiSheng] Microphone: {type(last).__name__}: {str(last)[:160]}", flush=True)
            raise MicError("麦克风打不开。可能被别的软件占用，或者 Windows 的“麦克风隐私设置”里没有允许桌面应用使用")

    def _callback(self, rate: int) -> Callable[..., None]:
        convert = Resampler(rate) if rate != RATE else bytes

        def on_block(data: Any, _frames: int, _time: Any, _status: Any) -> None:
            self.on_audio(convert(bytes(data)))

        return on_block

    def close(self) -> None:
        with self._lock:
            stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.abort()
                stream.close()
            except Exception:  # noqa: BLE001 - unplugged in the meantime
                pass

    @property
    def is_open(self) -> bool:
        return self._stream is not None
