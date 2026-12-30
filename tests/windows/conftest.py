import os
import sys
from pathlib import Path

if sys.platform == "win32" and os.environ.get("SUISHENG_REAL"):
    from skydive_agent.app.log import last_words

    # Started with `-p no:faulthandler`: that one also reports errors which Windows settles by itself, hundreds of them here.
    _out = Path(os.environ.get("SUISHENG_REAL_OUT") or Path(__file__).resolve().parents[2] / "dist" / "real")
    _out.mkdir(parents=True, exist_ok=True)
    last_words((_out / "crash.txt").open("a", encoding="utf-8"))

    def pytest_runtest_logreport(report):
        """At once, because nothing is printed at the end when the program is gone by then."""
        if report.failed:
            with (_out / "failed.txt").open("a", encoding="utf-8") as f:
                f.write(f"===== {report.nodeid} ({report.when})\n{report.longreprtext}\n" + "".join(f"--- {k}\n{v[-3000:]}\n" for k, v in report.sections))
