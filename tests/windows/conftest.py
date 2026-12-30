import os
import sys
from pathlib import Path

if sys.platform == "win32" and os.environ.get("SUISHENG_REAL"):
    from skydive_agent.app.log import last_words

    # Started with `-p no:faulthandler`: that one also reports errors which Windows settles by itself, hundreds of them here.
    _out = Path(os.environ.get("SUISHENG_REAL_OUT") or Path(__file__).resolve().parents[2] / "dist" / "real")
    _out.mkdir(parents=True, exist_ok=True)
    last_words((_out / "crash.txt").open("a", encoding="utf-8"))
