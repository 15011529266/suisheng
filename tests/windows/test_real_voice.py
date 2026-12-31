"""The larger models on a real Windows, in a folder like the one of a user with a Chinese name."""
from __future__ import annotations

import asyncio
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

if sys.platform != "win32" or not os.environ.get("SUISHENG_REAL"):
    pytest.skip("only on real Windows, with SUISHENG_REAL=1", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "windows"), str(ROOT / "tests"), str(ROOT / "windows")]

import numpy as np  # noqa: E402
from test_real_desktop import OUT, note  # noqa: E402

from skydive_agent.app.engine import LANGUAGE  # noqa: E402
from skydive_agent.app.hearing import Careful, memory, plausible  # noqa: E402
from skydive_agent.app.natural import Natural  # noqa: E402
from skydive_agent.app.packs import PACKS, PackError, Packs  # noqa: E402
from skydive_agent.app.voice import Resampler  # noqa: E402
from skydive_agent.app.weights import unsigned  # noqa: E402
from skydive_agent.audio.asr import LocalSenseVoiceASR  # noqa: E402
from skydive_agent.config import ASRConfig  # noqa: E402

SAID = ("打开网易云音乐，把音量调到三十。", "帮我把桌面上的截图都放到一个文件夹里。")


def processor() -> str:
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        return " ".join(str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).split())


def hear(folder: Path, spoken: list[bytes], how: str) -> list[str]:
    """What the careful recognizer makes of it. Without its time limit: these computers are slow."""

    async def go() -> list[str]:
        ear, out = Careful(folder), []
        t0 = time.perf_counter()
        await ear.wake()
        note(f"新识别（{how}）加载：{time.perf_counter() - t0:.1f} 秒")
        for pcm in spoken:
            t0 = time.perf_counter()
            out.append(await asyncio.get_running_loop().run_in_executor(ear._thread, ear._run, pcm, ()))
            note(f"新识别（{how}）：{len(pcm) / 32000:.1f} 秒的话用了 {time.perf_counter() - t0:.1f} 秒，听成“{out[-1]}”")
        ear.close()
        return out

    return asyncio.run(go())


def test_what_the_new_voice_says_is_understood_by_the_new_recognizer(tmp_path, monkeypatch):
    monkeypatch.setenv("SKYDIVE_LOCAL_ASR_DIR", str(Path(sys.executable).parents[1] / "models"))
    note(f"处理器：{processor()}，{os.cpu_count()} 个")
    folder = tmp_path / "用户 张三" / "随声"
    packs = Packs(folder, packs={i: replace(PACKS[i], ways=PACKS[i].ways[::-1], exact=()) for i in ("kokoro", "funasr-nano")})  # GitHub is near here

    async def fetch():
        for i in packs.packs:
            t0 = time.perf_counter()
            await packs.get(i)
            note(f"下载 {i}：{time.perf_counter() - t0:.0f} 秒")

    try:
        asyncio.run(fetch())
    except PackError as exc:
        note(f"没有测新的识别和声音：{exc}")
        pytest.skip(str(exc))

    voice = Natural(packs.ready)
    voice.warm_up()
    spoken = []
    for i, text in enumerate(SAID):
        x, rate = voice._make(text, "kokoro:9", 1.0)
        note(f"读“{text}”：{len(x) / rate:.2f} 秒，最响 {np.abs(x).max():.2f}")
        spoken.append(Resampler(rate)((x * 32767).astype(np.int16).tobytes()))
        (OUT / f"{i}.pcm").write_bytes(spoken[-1])
    note(f"朗读：每秒声音要算 {voice.pace['kokoro']:.2f} 秒，内存 {memory() / 1e9:.0f} GB，空闲 {memory(free=True) / 1e9:.0f} GB")

    quick = LocalSenseVoiceASR(ASRConfig(local_profile="sensevoice-small", language=LANGUAGE), auto_download=False)
    note(f"快的识别：{[quick._transcribe_sync(pcm, 16000) for pcm in spoken]}")
    nano = packs.ready("funasr-nano")
    hear(nano, spoken, "没有改写")  # only to compare
    t0 = time.perf_counter()
    assert unsigned(nano / "llm.int8.onnx") == 394
    note(f"改写：{time.perf_counter() - t0:.1f} 秒")
    heard = hear(nano, spoken, "改写后")
    assert "网易云音乐" in heard[0] and "截图" in heard[1] and all(plausible(a, b) for a, b in zip(SAID, heard, strict=True))
