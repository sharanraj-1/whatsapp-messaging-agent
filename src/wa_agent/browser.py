"""Connection to the user's own running Chrome through Browser Harness (CDP).

Browser Harness attaches to the Chrome you already have open, using Chrome's own
"Allow remote debugging" switch (chrome://inspect/#remote-debugging) and a per-connection
Allow prompt that only you can approve. Nothing here reads, copies or exports cookies,
passwords or profiles: it drives the tab you are already logged in to.
"""

from __future__ import annotations

import os

# Set before browser_harness is imported so the daemon it spawns inherits them.
os.environ.setdefault("BH_TELEMETRY", "0")  # no usage pings to browser-use
os.environ.setdefault("BH_TAB_MARKER", "0")  # don't rename the WhatsApp tab title

from browser_harness import helpers as h  # noqa: E402,F401  (also used as b.h for raw CDP)
from browser_harness.admin import ensure_daemon  # noqa: E402

REMOTE_DEBUGGING_HELP = (
    "Chrome isn't accepting a connection yet. In the Chrome window where WhatsApp Web is logged in:\n"
    "  1. open chrome://inspect/#remote-debugging\n"
    "  2. tick 'Allow remote debugging for this browser instance'\n"
    "  3. when Chrome asks 'Allow remote debugging?', click Allow (it asks once per connection)."
)


class BrowserError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _log_tail() -> str:
    try:
        from browser_harness.admin import _log_tail as tail

        return tail(None) or ""
    except Exception:
        return ""


def connect() -> None:
    try:
        ensure_daemon()
    except RuntimeError as exc:
        msg = f"{exc} {_log_tail()}"
        if "permission-blocked" in msg or "handshake-wait" in msg:
            raise BrowserError("approval_pending", "Chrome is showing 'Allow remote debugging?' — click Allow, then run this again.") from exc
        if "DevToolsActivePort" in msg or "remote-debugging" in msg:
            raise BrowserError("remote_debugging_off", REMOTE_DEBUGGING_HELP) from exc
        if "chrome-not-running" in msg:
            raise BrowserError("chrome_not_running", "Chrome isn't running. Open Chrome with WhatsApp Web logged in, then retry.") from exc
        raise BrowserError("connect_failed", f"Could not connect to Chrome: {exc}") from exc


def tabs_matching(prefix: str) -> list[dict]:
    return [t for t in h.list_tabs(include_chrome=False) if t["url"].startswith(prefix)]


def open_tab(url: str) -> str:
    return h.new_tab(url)


def attach(target_id: str, activate: bool) -> None:
    # No focus emulation: it makes every tab report "visible", which breaks picking the tab you're on.
    # When sending, the WhatsApp tab is brought to the front instead (activate_whatsapp_tab).
    h.switch_tab(target_id, activate=activate)


def js(expression: str):
    return h.js(expression)


def navigate(url: str) -> None:
    h.goto_url(url)


def click(x: float, y: float) -> None:
    h.click_at_xy(x, y)


def insert_text(text: str) -> None:
    h.type_text(text)


def press(key: str, modifiers: int = 0) -> None:
    h.press_key(key, modifiers)


def select_all() -> None:
    mods = h._select_all_modifier()
    ev = {"key": "a", "code": "KeyA", "modifiers": mods, "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 65}
    h.cdp("Input.dispatchKeyEvent", type="rawKeyDown", commands=["SelectAll"], **ev)
    h.cdp("Input.dispatchKeyEvent", type="keyUp", **ev)


def screenshot(path: str) -> str:
    return h.capture_screenshot(path)
