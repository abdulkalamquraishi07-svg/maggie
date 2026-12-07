"""PC control: windows, screenshots, keys, typing, scrolling, lock.
Maggie can't see the screen, only window titles. Risky actions ask the user to confirm."""
import ctypes
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

import keyboard

from ..registry import N, S, tool

user32 = ctypes.WinDLL("user32")  # private copy
WM_CLOSE = 0x0010
SW_RESTORE = 9

# Key combos that are harmless enough to press without asking.
SAFE_KEYS = {
    "ctrl+c", "ctrl+v", "ctrl+x", "ctrl+a", "ctrl+z", "ctrl+y", "ctrl+f", "ctrl+l", "ctrl+t", "ctrl+n",
    "ctrl+plus", "ctrl+minus", "ctrl+0", "alt+tab", "windows+d", "windows+tab", "enter", "esc", "space",
    "tab", "up", "down", "left", "right", "page up", "page down", "home", "end", "f5", "f11",
    "ctrl+tab", "ctrl+shift+tab", "alt+left", "alt+right",
}


def _windows() -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value.strip()
                if title and title != "Program Manager":
                    found.append((hwnd, title))
        return True

    user32.EnumWindows(cb_type(cb), 0)
    return found


def _find(fragment: str):
    frag = fragment.lower().strip()
    matches = [(h, t) for h, t in _windows() if frag in t.lower()]
    return matches[0] if matches else None


@tool("List the titles of the open windows, to know what is on screen.")
def list_windows():
    return [t for _, t in _windows()][:25]


@tool("Bring a window to the front by part of its title.",
      {"title_contains": S("Part of the window title, e.g. 'Chrome'")}, ["title_contains"])
def focus_window(title_contains: str):
    m = _find(title_contains)
    if not m:
        return f"No window matching {title_contains}."
    hwnd, title = m
    user32.ShowWindow(hwnd, SW_RESTORE)
    keyboard.press_and_release("alt")  # lets Windows allow the focus change
    user32.SetForegroundWindow(hwnd)
    return f"Focused {title}."


@tool("Close a window by part of its title. The app may ask to save first. Asks the user to confirm.",
      {"title_contains": S("Part of the window title")}, ["title_contains"],
      confirm="Close the window with {title_contains} in its title?")
def close_window(title_contains: str):
    m = _find(title_contains)
    if not m:
        return f"No window matching {title_contains}."
    user32.PostMessageW(m[0], WM_CLOSE, 0, 0)  # polite close, like clicking the X
    return f"Asked {m[1]} to close."


@tool("Minimize all windows and show the desktop.")
def minimize_all():
    keyboard.send("windows+d")
    return "Done."


def _norm(keys: str) -> str:
    return keys.lower().replace(" + ", "+").replace("control", "ctrl").replace("win+", "windows+").strip()


_MESSAGING = ("whatsapp", "telegram", "outlook", "gmail", "mail", "messenger", "instagram", "teams", "slack",
              "discord", "signal", "linkedin")


def _foreground_title() -> str:
    hwnd = user32.GetForegroundWindow()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _keys_confirm(keys: str):
    k = _norm(keys)
    if k in ("enter", "ctrl+enter") and any(m in _foreground_title().lower() for m in _MESSAGING):
        return f"Press {keys} in {_foreground_title()[:40]}? That will send the message."  # never send silently
    return None if k in SAFE_KEYS else f"Press {keys} on your keyboard?"


@tool("Press a keyboard shortcut in the active window, e.g. 'ctrl+c', 'alt+tab', 'enter'. "
      "Unusual combinations ask the user to confirm.",
      {"keys": S("Key or combo, e.g. ctrl+c")}, ["keys"], confirm=_keys_confirm)
def press_keys(keys: str):
    keyboard.send(_norm(keys))
    return f"Pressed {keys}."


@tool("Type text into the active window. Always asks the user to confirm first.",
      {"text": S("Text to type")}, ["text"],
      confirm=lambda text: f"Type {text[:80]}{'...' if len(text) > 80 else ''} into the active window?")
def type_text(text: str):
    time.sleep(0.4)
    keyboard.write(text, delay=0.01)
    return "Typed it."


@tool("Scroll the active window up or down.",
      {"direction": {"type": "string", "enum": ["up", "down"]}, "amount": N("Notches, default 5")}, ["direction"])
def scroll(direction: str, amount: int = 5):
    delta = 120 * max(1, min(int(amount), 30)) * (1 if direction == "up" else -1)
    user32.mouse_event(0x0800, 0, 0, ctypes.c_int(delta).value, 0)  # MOUSEEVENTF_WHEEL
    return f"Scrolled {direction}."


@tool("Take a screenshot of the whole screen and save it in the Pictures folder ON THE LAPTOP. It does not send "
      "anything: to send a screenshot to the user's phone, use send_screenshot.")
def take_screenshot():
    from PIL import ImageGrab

    folder = Path.home() / "Pictures" / "Maggie"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"screenshot_{datetime.now():%Y%m%d_%H%M%S}.png"
    ImageGrab.grab(all_screens=True).save(path)
    return f"Saved the screenshot to {path}."


@tool("Lock the computer.")
def lock_screen():
    user32.LockWorkStation()
    return "Locked."
