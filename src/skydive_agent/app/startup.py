"""Opening SuiSheng together with Windows: one value in the user's own part of the registry, which the Task Manager also shows."""
from __future__ import annotations

import os
import sys

NAME = "SuiSheng"
_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_ALLOWED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"  # what the Task Manager has switched off


def command() -> str:
    """What Windows is to run. "" when this is no installed copy."""
    exe = os.environ.get("SUISHENG_EXE", "")
    return f'"{exe}" --quiet' if sys.platform == "win32" and os.path.isfile(exe) else ""


def is_on() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN) as key:
            winreg.QueryValueEx(key, NAME)
    except OSError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _ALLOWED) as key:
            state = winreg.QueryValueEx(key, NAME)[0]
        return not (state and state[0] & 1)
    except (OSError, TypeError):
        return True


def keep_true() -> None:
    """The program may have been installed again in another folder."""
    if command() and is_on():
        switch(True)


def switch(on: bool) -> bool:
    """Returns how it is now."""
    if sys.platform != "win32":
        return False
    import winreg

    for place in (_ALLOWED, *(() if on else (_RUN,))):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, place, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, NAME)
        except OSError:
            pass  # it was not there
    if on and (what := command()):
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, what)
        except OSError:
            pass
    return is_on()
