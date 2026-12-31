"""Build the Windows package on Linux or Windows: `python windows/package.py`.

dist/SuiSheng/            the program with its own Python, all packages and the speech model
dist/SuiSheng-Setup.exe   the installer made from it
dist/SuiSheng-Update.exe  the same without Python and the speech model, for who has those already
dist/update.json          what an installed SuiSheng reads to find out about this version

Needs Python 3.12 (the byte code has to match), uv, Go 1.21+ and NSIS (makensis).
Nothing has to be downloaded on the user's computer before it works: everything comes from here, pinned by hash.
The larger models for hearing and speaking are fetched later by the program itself, see app/packs.py.
"""
from __future__ import annotations

import argparse
import compileall
import concurrent.futures
import hashlib
import inspect
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VOICE = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
FILES = {
    "python.tar.gz": (
        "https://github.com/astral-sh/python-build-standalone/releases/download/20260718/cpython-3.12.13%2B20260718-x86_64-pc-windows-msvc-install_only_stripped.tar.gz",
        "0d422a1439ec308e03f47df551bc30f5994727c456e414b026d202bcda9b7c1c"),
    "voice.tar.bz2": (
        f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{VOICE}.tar.bz2",
        "7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e"),
    "silero.whl": (
        "https://files.pythonhosted.org/packages/45/e4/5b8e7edbd7dd64c56a5f2b6794cef3479a9cf6953cd369386a94e5a45f21/silero_vad-6.3-py3-none-any.whl",
        "4ac390372ab796e13051684f3f61bb87e2ee49ed947626285f4d55a19e6a3b90"),
}
WINRES = "github.com/tc-hib/go-winres@v0.3.3"
# Parts of Python and of the packages that the program never touches.
PYTHON_EXTRA = ("include", "libs", "Scripts", "Lib/test", "Lib/idlelib", "Lib/ensurepip", "Lib/lib2to3", "Lib/turtledemo", "Lib/venv", "Lib/pydoc_data",
                "Lib/site-packages", "Lib/tkinter/test", "DLLs/_test*.pyd", "DLLs/_ctypes_test.pyd", "tcl/tk8.6/demos", "tcl/tcl8.6/tzdata", "tcl/**/*.lib")
PACKAGE_EXTRA = ("Scripts", "bin", "PyWin32.chm", "pythonwin", "adodbapi", "isapi", "win32com/demos", "win32com/test", "win32/Demos", "win32/test", "win32/include", "win32/libs",
                 "win32comext/*/demos", "win32comext/*/test", "win32comext/axdebug", "win32comext/axscript", "onnxruntime/transformers", "onnxruntime/quantization", "onnxruntime/tools",
                 "onnxruntime/capi/onnxruntime.dll", "sherpa_onnx/lib/*.lib", "sherpa_onnx/lib/sherpa-onnx-c*-api.dll", "sherpa_onnx/include", "numpy/**/tests", "numpy/f2py", "psutil/tests",
                 "_sounddevice_data/portaudio-binaries/*32bit*", "_sounddevice_data/portaudio-binaries/*arm64*", "_sounddevice_data/portaudio-binaries/*.dylib", "**/*.pyi")


def say(text: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {text}", flush=True)


def run(*args: str | Path, **kw) -> None:
    subprocess.run([str(a) for a in args], check=True, **kw)


def fetch(name: str, cache: Path) -> Path:
    url, digest = FILES[name]
    path = cache / name
    if not path.is_file() or sha(path) != digest:
        say(f"Download {name}")
        part = path.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=60) as r, part.open("wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        if sha(part) != digest:
            raise SystemExit(f"{name}: the download is not the file that was pinned")
        part.replace(path)
    return path


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def drop(base: Path, patterns: tuple[str, ...]) -> None:
    for pattern in patterns:
        for p in sorted(base.glob(pattern), reverse=True):
            if p.is_dir():
                shutil.rmtree(p)
            elif p.exists():
                p.unlink()


def version() -> str:
    return re.search(r'^VERSION = "([\d.]+)"', (ROOT / "src/skydive_agent/app/version.py").read_text("utf-8"), re.M)[1]  # type: ignore[index]


def runtime() -> str:
    """The name of Python, the packages and the speech model as they are put together here. An update needs them only when it changes."""
    what = [FILES, PYTHON_EXTRA, PACKAGE_EXTRA, (ROOT / "windows/requirements.txt").read_text("utf-8"), inspect.getsource(put_python), inspect.getsource(put_voice)]
    return hashlib.sha256(json.dumps(what).encode()).hexdigest()[:16]


def news() -> list[str]:
    """The points at the top of the release notes, as plain text."""
    path = ROOT / "docs" / "releases" / f"{version()}.md"
    lines = path.read_text("utf-8").splitlines() if path.is_file() else []
    return [re.sub(r"\*\*|`", "", ln[2:]).strip() for ln in lines if ln.startswith("- ")][:4]


# ---------------------------------------------------------------------- the parts, each into its own folder
def put_python(out: Path, cache: Path) -> None:
    with tarfile.open(fetch("python.tar.gz", cache)) as tar:
        tar.extractall(out, filter="data")
    home = out / "python"
    drop(home, PYTHON_EXTRA)
    packages = home / "Lib" / "site-packages"
    run("uv", "pip", "install", "-q", "--python-platform", "x86_64-pc-windows-msvc", "--python-version", "3.12", "--only-binary", ":all:", "--require-hashes", "--no-deps",
        "--link-mode", "copy", "--target", packages, "-r", ROOT / "windows/requirements.txt")
    for dll in ("msvcp140.dll", "msvcp140_1.dll", "vcomp140.dll", "concrt140.dll"):  # next to python.exe, where every library finds them
        found = next((p for p in packages.parent.parent.rglob("*") if p.name.lower() == dll), None)
        if found is None:
            raise SystemExit(f"{dll} is missing")
        shutil.copy2(found, home / dll)
    drop(packages, (*PACKAGE_EXTRA, "*.dll", "msvc_runtime*.pyd"))
    for p in home.rglob("__pycache__"):
        shutil.rmtree(p)


def put_voice(out: Path, cache: Path) -> None:
    models, ready = out / "models" / "sensevoice", cache / FILES["voice.tar.bz2"][1][:16]  # unpacking takes 20 seconds, once is enough
    if not ready.is_dir():
        part = ready.with_suffix(".part")
        part.mkdir(exist_ok=True)
        with tarfile.open(fetch("voice.tar.bz2", cache)) as tar:
            for name in ("model.int8.onnx", "tokens.txt"):
                with tar.extractfile(f"{VOICE}/{name}") as src, (part / name).open("wb") as dst:  # type: ignore[union-attr]
                    shutil.copyfileobj(src, dst, 1 << 20)
        part.replace(ready)
    shutil.copytree(ready, models)
    with zipfile.ZipFile(fetch("silero.whl", cache)) as z:
        (out / "models" / "silero_vad.onnx").write_bytes(z.read("silero_vad/data/silero_vad.onnx"))
        (out / "licenses").mkdir(exist_ok=True)
        (out / "licenses" / "Silero-VAD.txt").write_bytes(z.read("silero_vad-6.3.dist-info/licenses/LICENSE"))


def put_program(out: Path) -> None:
    clean = shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info")
    shutil.copytree(ROOT / "src", out / "src", ignore=clean)
    (out / "windows").mkdir()
    for name in ("suisheng", "look", "sayings", "bar", "cards", "canvas", "pages", "flows", "ui_theme"):
        shutil.copy2(ROOT / "windows" / f"{name}.py", out / "windows")
    shutil.copytree(ROOT / "windows" / "licenses", out / "licenses", dirs_exist_ok=True)
    (out / "runtime.txt").write_text(runtime(), "ascii")
    (out / "assets").mkdir()
    for name in ("SuiSheng.ico", "SuiSheng.png"):
        shutil.copy2(ROOT / "assets" / name, out / "assets")
    for name in ("LICENSE", "NOTICE"):
        # Notepad and older tools want Windows line endings, and a BOM tells them that this is UTF-8.
        (out / f"{name}.txt").write_text((ROOT / name).read_text("utf-8"), "utf-8-sig", newline="\r\n")


def put_launcher(out: Path, work: Path) -> None:
    code = work / "launcher"
    shutil.copytree(ROOT / "windows" / "launcher", code)
    here = code / "cmd" / "launcher"
    shutil.copy2(ROOT / "assets" / "SuiSheng.ico", here)
    v = version()
    info = {
        "RT_GROUP_ICON": {"APP": {"0000": "SuiSheng.ico"}},
        "RT_MANIFEST": {"#1": {"0409": {"identity": {"name": "SuiSheng", "version": v}, "minimum-os": "win10", "execution-level": "as invoker", "dpi-awareness": "per monitor v2", "use-common-controls-v6": True}}},
        "RT_VERSION": {"#1": {"0000": {"fixed": {"file_version": v, "product_version": v}, "info": {"0804": {
            "FileDescription": "随声", "ProductName": "随声 SuiSheng", "FileVersion": v, "ProductVersion": v, "OriginalFilename": "SuiSheng.exe", "LegalCopyright": "Apache License 2.0"}}}}},
    }
    (here / "winres.json").write_text(json.dumps(info, ensure_ascii=False), "utf-8")
    run("go", "run", WINRES, "make", "--in", "winres.json", "--arch", "amd64", cwd=here, env={**os.environ, "GOFLAGS": "-mod=mod"})
    run("go", "build", "-trimpath", "-ldflags=-s -w -H=windowsgui", "-o", out / "SuiSheng.exe", "./cmd/launcher", cwd=code, env={**os.environ, "CGO_ENABLED": "0", "GOOS": "windows", "GOARCH": "amd64"})


def byte_code(out: Path) -> None:
    """Compiled here, so that the first start on the user's computer is as quick as every other."""
    for part in ("python/Lib", "src", "windows"):
        compileall.compile_dir(out / part, quiet=2, workers=0, stripdir=str(out), invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)


def installer(out: Path, dist: Path, quick: bool, small: bool = False) -> Path:
    setup = dist / f"SuiSheng-{'Update' if small else 'Setup'}.exe"
    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file()) // 1024
    flag = "/" if os.name == "nt" else "-"
    run("makensis", f"{flag}V2", f"{flag}INPUTCHARSET", "UTF8", f"{flag}DVERSION={version()}", f"{flag}DSOURCE={out}", f"{flag}DTARGET={setup}", f"{flag}DSIZE={size}", f"{flag}DRUNTIME={runtime()}",
        *([f"{flag}DQUICK"] if quick else []), *([f"{flag}DSMALL"] if small else []), ROOT / "windows" / "installer.nsi")
    return setup


def announce(out: Path, dist: Path, full: Path, small: Path) -> None:
    def weight(*parts: str) -> int:
        return sum(p.stat().st_size for part in parts for p in ((out / part).rglob("*") if (out / part).is_dir() else (out / part,)) if p.is_file())

    program = weight("src", "windows", "assets", "licenses", "SuiSheng.exe")
    entry = lambda p, disk: {"name": p.name, "size": p.stat().st_size, "sha256": sha(p), "disk": disk}  # noqa: E731
    data = {"version": version(), "runtime": runtime(), "full": entry(full, program + weight("python", "models")), "small": entry(small, program), "news": news()}
    (dist / "update.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dist", type=Path, default=ROOT / "dist")
    ap.add_argument("--cache", type=Path, default=Path(os.environ.get("SUISHENG_BUILD_CACHE") or Path.home() / ".cache" / "suisheng-build"))
    ap.add_argument("--no-installer", action="store_true", help="only the folder")
    ap.add_argument("--quick", action="store_true", help="for tests: a larger installer in half a minute instead of seven")
    a = ap.parse_args()
    if sys.version_info[:2] != (3, 12):
        raise SystemExit(f"Python 3.12 is needed, this is {sys.version.split()[0]}")
    for tool in ("uv", "go", *(() if a.no_installer else ("makensis",))):
        if shutil.which(tool) is None:
            raise SystemExit(f"{tool} is missing")
    a.dist.mkdir(parents=True, exist_ok=True)
    a.cache.mkdir(parents=True, exist_ok=True)
    out, work = a.dist.resolve() / "SuiSheng", a.dist.resolve() / "work"
    for old in (out, work):
        if old.exists():
            shutil.rmtree(old)
    out.mkdir()
    work.mkdir()
    with concurrent.futures.ThreadPoolExecutor() as pool:
        jobs = [pool.submit(put_python, out, a.cache), pool.submit(put_voice, out, a.cache), pool.submit(put_program, out), pool.submit(put_launcher, out, work)]
        for job in concurrent.futures.as_completed(jobs):
            job.result()
    say("Compile")
    byte_code(out)
    shutil.rmtree(work)
    say(f"{out}: {sum(p.stat().st_size for p in out.rglob('*') if p.is_file()) / 1e6:.0f} MB")
    if not a.no_installer:
        small, setup = (installer(out, a.dist.resolve(), a.quick, s) for s in (True, False))
        announce(out, a.dist.resolve(), setup, small)
        for p in (setup, small):
            say(f"{p}: {p.stat().st_size / 1e6:.1f} MB, SHA-256 {sha(p)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
