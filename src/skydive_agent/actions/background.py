"""Operate controls through their interfaces: no mouse, no keyboard, no window brought to the front."""
from __future__ import annotations

from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

from .locator import PAT_EXPAND, PAT_INVOKE, PAT_LEGACY, PAT_SCROLL, PAT_SELECT, PAT_TOGGLE, PAT_TEXT, PAT_VALUE, Control, Locator

EM_SETSEL, EM_REPLACESEL, WM_GETTEXT, WM_GETTEXTLENGTH, WM_SETTEXT = 0xB1, 0xC2, 0x0D, 0x0E, 0x0C


class Background:
    def __init__(self, locator: Locator, api: Any) -> None:
        self.locator, self.api = locator, api

    # -- clicking
    @staticmethod
    def click_method(c: Control) -> str:
        """Which interface stands for a click on this control; "" when only the mouse will do."""
        if c.ref is None or not c.enabled or c.editable and c.type != "combobox":
            return ""
        if c.type in ("checkbox",) and "toggle" in c.can:
            return "toggle"
        if c.type in ("radio", "tab", "listitem", "treeitem", "cell") and "select" in c.can:
            return "select"
        if c.type == "combobox" and "expand" in c.can:
            return "expand"
        if "invoke" in c.can:
            return "invoke"
        if "toggle" in c.can:
            return "toggle"
        if c.type in ("menuitem", "treeitem", "button") and "expand" in c.can:
            return "expand"
        return ""

    def click(self, c: Control) -> str:
        """Returns the interface that was used, "" when the control has none or refused."""
        how = self.click_method(c)
        if not how:
            return ""

        def job(u: Any) -> bool:
            if how == "invoke":
                u.pattern(c.ref, PAT_INVOKE, "IUIAutomationInvokePattern").Invoke()
            elif how == "toggle":
                u.pattern(c.ref, PAT_TOGGLE, "IUIAutomationTogglePattern").Toggle()
            elif how == "select":
                u.pattern(c.ref, PAT_SELECT, "IUIAutomationSelectionItemPattern").Select()
            else:
                p = u.pattern(c.ref, PAT_EXPAND, "IUIAutomationExpandCollapsePattern")
                p.Collapse() if c.expanded else p.Expand()
            return True

        try:
            self.locator.act(job, timeout=0.9)
        except FutureTimeout:
            return how  # typical for a button that opens a modal window: the call returns when it is closed
        except Exception:  # noqa: BLE001 - the program refused; the mouse is still an option
            return ""
        return how

    def default_action(self, c: Control) -> bool:
        def job(u: Any) -> bool:
            u.pattern(c.ref, PAT_LEGACY, "IUIAutomationLegacyIAccessiblePattern").DoDefaultAction()
            return True

        try:
            return self.locator.act(job, timeout=0.9)
        except FutureTimeout:
            return True
        except Exception:  # noqa: BLE001
            return False

    # -- text
    def set_text(self, c: Control, text: str) -> bool:
        """Replace the whole content of an input box. The caller reads it back to be sure."""
        if c.ref is None or not c.enabled:
            return False
        crlf = text.replace("\r\n", "\n").replace("\n", "\r\n")
        if self._classic(c) and not c.readonly and self.api.message(c.hwnd, EM_SETSEL, 0, -1) is not None:
            # As if it had been typed over: the program hears of the change. A box with several lines keeps quiet
            # about a text that is set in one of the ways below, and its "Save" button would stay grey.
            if self.api.message_text(c.hwnd, EM_REPLACESEL, 1, crlf) is not None:
                return True
        if "value" in c.can:
            def job(u: Any) -> bool:
                u.pattern(c.ref, PAT_VALUE, "IUIAutomationValuePattern").SetValue(text)
                return True

            try:
                if self.locator.act(job, timeout=1.5):
                    return True
            except Exception:  # noqa: BLE001
                pass
        return self._classic(c) and self.api.message_text(c.hwnd, WM_SETTEXT, 0, crlf) is not None

    @staticmethod
    def _classic(c: Control) -> bool:
        """An edit box of Windows itself, which can be talked to with messages."""
        return bool(c.hwnd) and c.cls.lower().startswith(("edit", "richedit", "windowsforms10.edit", "windowsforms10.richedit"))

    def select_all(self, c: Control) -> bool:
        """Select what is in a text box. Older programs do not know Ctrl+A in a box with several lines."""
        if c.ref is None:
            return False

        def job(u: Any) -> bool:
            u.pattern(c.ref, PAT_TEXT, "IUIAutomationTextPattern").DocumentRange.Select()
            return True

        try:
            return self.locator.act(job, timeout=0.9)
        except Exception:  # noqa: BLE001 - the key is pressed anyway
            return False

    def append_text(self, c: Control, text: str) -> bool:
        """Insert at the caret of a classic edit box without focusing it."""
        if not self._classic(c):
            return False
        crlf = text.replace("\r\n", "\n").replace("\n", "\r\n")
        return self.api.message_text(c.hwnd, EM_REPLACESEL, 1, crlf) is not None

    # -- the rest
    def scroll(self, c: Control, direction: str, amount: int) -> bool:
        if c.ref is None or "scroll" not in c.can:
            return False
        big = amount >= 3
        inc, dec, none = (3 if big else 4), (0 if big else 1), 2  # Large/SmallIncrement, Large/SmallDecrement, NoAmount
        h, v = {"down": (none, inc), "up": (none, dec), "right": (inc, none), "left": (dec, none)}[direction]
        times = max(1, round(amount / 3)) if big else amount

        def job(u: Any) -> bool:
            p = u.pattern(c.ref, PAT_SCROLL, "IUIAutomationScrollPattern")
            before = (p.CurrentHorizontalScrollPercent, p.CurrentVerticalScrollPercent)
            for _ in range(times):
                p.Scroll(h, v)
            return (p.CurrentHorizontalScrollPercent, p.CurrentVerticalScrollPercent) != before

        try:
            return self.locator.act(job, timeout=1.2)
        except Exception:  # noqa: BLE001
            return False

    def focus(self, c: Control) -> bool:
        if c.ref is None:
            return False

        def job(u: Any) -> bool:
            c.ref.SetFocus()
            return True

        try:
            return self.locator.act(job, timeout=0.6)
        except Exception:  # noqa: BLE001
            return False
