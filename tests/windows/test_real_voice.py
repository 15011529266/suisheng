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
from test_real_desktop import note  # noqa: E402

from skydive_agent.app.hearing import Careful, memory, plausible  # noqa: E402
from skydive_agent.app.natural import Natural  # noqa: E402
from skydive_agent.app.packs import PACKS, PackError, Packs  # noqa: E402
from skydive_agent.app.voice import Resampler  # noqa: E402


def test_what_the_new_voice_says_is_understood_by_the_new_recognizer(tmp_path):
    folder = tmp_path / "用户 张三" / "随声"
    packs = Packs(folder, packs={i: replace(PACKS[i], ways=PACKS[i].ways[::-1]) for i in ("kokoro", "funasr-nano")})  # GitHub is near here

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
    said = ("打开网易云音乐，把音量调到三十。", "帮我把桌面上的截图都放到一个文件夹里。")
    spoken = []
    for text in said:
        x, rate = voice._make(text, "kokoro:9", 1.0)
        assert len(x) > rate and 0.05 < np.abs(x).max() <= 1.0
        spoken.append(Resampler(rate)((x * 32767).astype(np.int16).tobytes()))
    note(f"朗读：每秒声音要算 {voice.pace['kokoro']:.2f} 秒，内存 {memory() / 1e9:.0f} GB，空闲 {memory(free=True) / 1e9:.0f} GB")

    async def hear():
        ear, out = Careful(packs.ready("funasr-nano")), []
        t0 = time.perf_counter()
        await ear.wake()
        note(f"新识别加载：{time.perf_counter() - t0:.1f} 秒")
        for pcm in spoken:
            t0 = time.perf_counter()
            loop = asyncio.get_running_loop()
            out.append(await loop.run_in_executor(ear._thread, ear._run, pcm, ()))  # without the time limit: these computers are slow
            note(f"新识别：{len(pcm) / 32000:.1f} 秒的话用了 {time.perf_counter() - t0:.1f} 秒，听成“{out[-1]}”")
        ear.close()
        return out

    heard = asyncio.run(hear())
    assert "网易云音乐" in heard[0] and "截图" in heard[1] and all(plausible(a, b) for a, b in zip(said, heard, strict=True))
