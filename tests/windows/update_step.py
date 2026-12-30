"""What the program does after a click on "更新": look, download, check, start the installer. Arguments: folder of the installation, [address instead of GitHub]."""
import asyncio
import os
import sys
import time
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root / "src"))

from skydive_agent.app.update import Updater  # noqa: E402
from skydive_agent.app.version import VERSION  # noqa: E402


async def main() -> None:
    other = {"site": sys.argv[2], "api": sys.argv[2] + "/api"} if len(sys.argv) > 2 else {}
    u = Updater(Path(os.environ["LOCALAPPDATA"]) / "SuiSheng" / "update", root=root, **other)
    began = time.monotonic()
    release = await u.look()
    assert release is not None, f"nothing newer than {VERSION}"
    print(f"{VERSION} -> {release.version}, {release.fitting(u.runtime)}, {release.news}", flush=True)
    setup = await u.fetch(release)
    print(f"{setup.name} after {time.monotonic() - began:.1f} s", flush=True)
    u.install(setup, release)


asyncio.run(main())
