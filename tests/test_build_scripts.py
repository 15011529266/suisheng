"""Regression checks for the Windows build / install scripts."""
from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "windows"))

REPO_ROOT = Path(__file__).resolve().parent.parent


def _text(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def test_gitignore_covers_windows_build_outputs():
    entries = {ln.strip() for ln in _text(".gitignore").splitlines()}
    for expected in ("windows/build/", "windows/*.spec", "dist/"):
        assert expected in entries, f".gitignore must ignore build artifact {expected!r}"


def test_build_exe_bat_aborts_on_failure_and_resolves_icon_in_both_layouts():
    bat = _text("windows/build_exe.bat")
    # Source checkout layout (windows/) and packaged zip layout (root/) both ship the icon at assets/.
    assert "--icon=assets\\SuiSheng.ico" in bat
    assert "--icon=..\\assets\\SuiSheng.ico" in bat
    # A failed pip install / PyInstaller run must exit non-zero instead of printing [OK].
    assert bat.count("if errorlevel 1") >= 2
    assert 'if not exist "dist\\SuiSheng.exe"' in bat
    ok_index = bat.index("[OK] Standalone executable ready")
    assert "exit /b 1" in bat[:ok_index]


def test_install_windows_bat_checks_python_version_and_venv_creation():
    bat = _text("windows/install_windows.bat")
    assert "sys.version_info >= (3, 11)" in bat
    assert 'if not exist ".venv\\Scripts\\python.exe"' in bat


def test_every_download_of_the_package_is_pinned():
    import package

    for name, (url, digest) in package.FILES.items():
        assert url.startswith("https://"), name
        assert len(digest) == 64, name
    lines = [ln for ln in _text("windows/requirements.txt").splitlines() if re.match(r"[a-z]", ln)]
    assert len(lines) > 40
    for ln in lines:
        assert "==" in ln and ln.endswith("\\"), f"no hash: {ln}"
    # what pyproject asks for on Windows has to be in the pinned list
    pinned = {re.split(r"==", ln)[0].replace("_", "-").lower() for ln in lines}
    wanted = tomllib.loads(_text("pyproject.toml"))["project"]
    for dep in [*wanted["dependencies"], *wanted["optional-dependencies"]["windows"]]:
        if "darwin" not in dep:
            assert re.match(r"[A-Za-z0-9._-]+", dep)[0].replace("_", "-").replace(".", "-").lower() in pinned, dep


def test_the_package_holds_every_window_module_that_is_imported():
    import package

    source = Path(package.__file__).read_text("utf-8")
    copied = set(re.search(r'for name in \(("suisheng".*?)\):', source)[1].replace('"', "").replace(" ", "").split(","))
    here = {p.stem for p in (REPO_ROOT / "windows").glob("*.py")}
    todo, seen = ["suisheng"], set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for m in re.finditer(r"^\s*(?:import|from \.? ?import|from) (\w+)", _text(f"windows/{name}.py"), re.M):
            if m[1] in here:
                todo.append(m[1])
    assert seen == copied


def test_both_packages_unpack_and_exchange_the_same_parts():
    nsi = _text("windows/installer.nsi")
    each = nsi[nsi.index("!macro EachPart") : nsi.index("; Moves one part")]
    parts = re.findall(r'\$\{WHAT\} "([^"]+)"', each)
    unpacked = re.findall(r'!insertmacro Unpack "([^"]+)"', nsi) + re.findall(r'^  File "\$\{SOURCE\}/([^"]+)"', nsi, re.M)
    assert {p.split("\\")[0] for p in parts} == set(unpacked) and parts[-1] == "runtime.txt"  # last: an old Python never gets the new name
    removed = nsi[nsi.index("!macro RemoveFiles") :]
    for p in parts:
        assert f'"$INSTDIR\\{p}"' in removed, p
    assert "File /r \"${SOURCE}/${PART}/*\"" in nsi


def test_the_name_of_the_runtime_changes_with_what_is_in_it(monkeypatch):
    import package

    before = package.runtime()
    assert re.fullmatch(r"[0-9a-f]{16}", before) and package.runtime() == before
    monkeypatch.setattr(package, "PACKAGE_EXTRA", (*package.PACKAGE_EXTRA, "x"))
    assert package.runtime() != before


def test_the_release_notes_begin_with_what_the_program_shows():
    import package

    from skydive_agent.app.version import VERSION

    assert package.version() == VERSION
    news = package.news()
    assert 1 <= len(news) <= 4 and all(4 < len(n) <= 60 and "*" not in n for n in news)
    assert _text(f"docs/releases/{VERSION}.md").startswith("- ")


def test_the_installer_removes_only_what_it_brought():
    nsi = _text("windows/installer.nsi")
    assert 'RMDir /r "$INSTDIR"' not in nsi, "the user may have chosen a folder with other files in it"
    assert "RequestExecutionLevel user" in nsi
    # the question about settings and history: "no" is the answer when nobody is asked
    assert "/SD IDNO" in nsi
