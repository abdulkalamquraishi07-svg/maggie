import difflib
import json
import os
import re
import subprocess
import threading
import webbrowser
from urllib.parse import quote_plus

import keyboard

from ..registry import N, S, tool

APP_ALIASES = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "task manager": "taskmgr.exe",
    "command prompt": "cmd.exe",
    "settings": "ms-settings:",
    "chrome": "chrome.exe",
    "edge": "msedge.exe",
    "word": "winword.exe",
    "excel": "excel.exe",
    "spotify": "spotify.exe",
}


_start_apps: dict[str, str] | None = None  # Start menu name -> AppID
_apps_lock = threading.Lock()


def _installed_apps() -> dict[str, str]:
    """Everything in the Start menu, including Microsoft Store apps like WhatsApp (read once, ~2 s)."""
    global _start_apps
    with _apps_lock:
        if _start_apps is None:
            try:
                r = subprocess.run(
                    ["powershell", "-NoProfile", "-Command",
                     "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
                    capture_output=True, text=True, timeout=20, creationflags=0x08000000)  # no console window
                data = json.loads(r.stdout or "[]")
                data = [data] if isinstance(data, dict) else data
                _start_apps = {d["Name"]: d["AppID"] for d in data if d.get("Name") and d.get("AppID")}
            except Exception as e:
                print("couldn't read the Start menu apps:", e, flush=True)
                _start_apps = {}
    return _start_apps


def warm_up_apps():
    threading.Thread(target=_installed_apps, daemon=True).start()


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _find_app(name: str):
    apps = _installed_apps()
    want = _norm(name)
    if not want:
        return None
    by_norm = {_norm(k): k for k in apps}
    if want in by_norm:
        return by_norm[want]
    starts = [k for n, k in by_norm.items() if n.startswith(want)]
    if starts:
        return min(starts, key=len)
    contains = [k for n, k in by_norm.items() if want in n]
    if contains:
        return min(contains, key=len)
    close = difflib.get_close_matches(want, list(by_norm), n=1, cutoff=0.75)
    return by_norm[close[0]] if close else None


@tool("Open an installed app by name, e.g. notepad, chrome, whatsapp, instagram, spotify, telegram, camera.",
      {"name": S("App name")}, ["name"])
def open_app(name: str):
    key = name.lower().strip()
    if key in APP_ALIASES:
        try:
            os.startfile(APP_ALIASES[key])  # no shell, so no command injection
            return f"Opened {name}."
        except OSError:
            pass
    found = _find_app(name)
    if found:
        # Same as clicking it in the Start menu; the AppID comes from Windows, not from the user.
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{_installed_apps()[found]}"])
        return f"Opened {found}."
    try:
        os.startfile(name.strip())
        return f"Opened {name}."
    except OSError:
        close = difflib.get_close_matches(name, list(_installed_apps()), n=3, cutoff=0.5)
        hint = f" Did you mean {', '.join(close)}?" if close else ""
        return f"I couldn't find an app called {name}.{hint}"


BROWSERS = {"brave": "brave.exe", "chrome": "chrome.exe", "google chrome": "chrome.exe", "edge": "msedge.exe",
            "microsoft edge": "msedge.exe", "firefox": "firefox.exe", "opera": "opera.exe"}
BROWSER_PARAM = {"type": "string", "enum": ["default", "brave", "chrome", "edge", "firefox", "opera"],
                 "description": "Only if the user named a browser; otherwise default."}


def _browser_exe(name: str):
    """Path of an installed browser, from Windows' App Paths registry."""
    import winreg

    exe = BROWSERS.get((name or "").lower().strip())
    if not exe:
        return None
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as k:
                path = winreg.QueryValue(k, None)
                if path and os.path.exists(path.strip('"')):
                    return path.strip('"')
        except OSError:
            continue
    return None


def open_in_browser(url: str, browser: str = "default") -> str:
    """Open url in the named browser, or the default one. Returns which browser was used."""
    if browser and browser != "default":
        exe = _browser_exe(browser)
        if exe:
            subprocess.Popen([exe, url])  # url is passed as one argument, no shell
            return browser.title()
    webbrowser.open(url)
    return "your browser"


@tool("Search the web in a browser.", {"query": S("Search query"), "browser": BROWSER_PARAM}, ["query"])
def web_search(query: str, browser: str = "default"):
    used = open_in_browser(f"https://www.google.com/search?q={quote_plus(query)}", browser)
    return f"Searching for {query} in {used}."


@tool("Open a website URL in a browser.", {"url": S("Full http(s) URL"), "browser": BROWSER_PARAM}, ["url"])
def open_url(url: str, browser: str = "default"):
    if not url.startswith(("http://", "https://")):
        return "Only http and https links are allowed."
    return f"Opened in {open_in_browser(url, browser)}."


def _volume():
    from pycaw.pycaw import AudioUtilities

    dev = AudioUtilities.GetSpeakers()
    if hasattr(dev, "EndpointVolume"):  # newer pycaw
        return dev.EndpointVolume
    from ctypes import POINTER, cast

    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import IAudioEndpointVolume

    iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)  # older pycaw
    return cast(iface, POINTER(IAudioEndpointVolume))


@tool("Set system volume from 0 to 100.", {"level": N("Volume percent 0-100")}, ["level"])
def set_volume(level: int):
    level = max(0, min(100, int(level)))
    _volume().SetMasterVolumeLevelScalar(level / 100, None)
    return f"Volume set to {level} percent."


@tool("Mute or unmute the system volume.", {"muted": {"type": "boolean"}}, ["muted"])
def set_mute(muted: bool):
    _volume().SetMute(1 if muted else 0, None)
    return "Muted." if muted else "Unmuted."


@tool("Control media playback.",
      {"action": {"type": "string", "enum": ["play_pause", "next", "previous"]}}, ["action"])
def media_control(action: str):
    keys = {"play_pause": "play/pause media", "next": "next track", "previous": "previous track"}
    if action not in keys:
        return "Unknown action."
    keyboard.send(keys[action])
    return "Done."


# ---------------------------------------------------------------- Bluetooth, Wi-Fi and Settings pages

_RADIOS_PS1 = os.path.join(os.path.dirname(__file__), "radios.ps1")


def _radio(kind: str, state: str = "") -> str:
    args = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", _RADIOS_PS1, "-Kind", kind]
    if state:
        args += ["-State", state]
    r = subprocess.run(args, capture_output=True, text=True, timeout=30, creationflags=0x08000000)
    return (r.stdout.strip().splitlines() or ["ERROR " + r.stderr.strip()[:120]])[-1]


def _radio_reply(name: str, action: str, result: str) -> str:
    if result == "NONE":
        return f"This laptop doesn't seem to have {name}."
    if result.startswith(("DENIED", "ERROR")):
        return f"Error: Windows didn't let me change {name} ({result}). It can be switched in Settings."
    if action == "status":
        return f"{name} is {result.lower()}."
    return f"{name} is now {result.lower()}."


ONOFF = {"type": "string", "enum": ["on", "off", "status"]}


@tool("Turn Bluetooth on or off, or check whether it's on. Turn it on before playing to a Bluetooth speaker or headphones.",
      {"action": ONOFF}, ["action"],
      confirm=lambda action: ("Turn Bluetooth off? Any Bluetooth speaker, headphones or mouse will disconnect."
                              if action == "off" else None))
def bluetooth(action: str):
    return _radio_reply("Bluetooth", action, _radio("Bluetooth", {"on": "On", "off": "Off"}.get(action, "")))


@tool("Turn Wi-Fi on or off, or check whether it's on.",
      {"action": ONOFF}, ["action"],
      confirm=lambda action: ("Turn Wi-Fi off? I need the internet to think, so I won't be able to answer "
                              "until it's back on." if action == "off" else None))
def wifi(action: str):
    return _radio_reply("Wi-Fi", action, _radio("WiFi", {"on": "On", "off": "Off"}.get(action, "")))


SETTINGS_PAGES = {
    "bluetooth": "ms-settings:bluetooth", "wifi": "ms-settings:network-wifi", "network": "ms-settings:network",
    "display": "ms-settings:display", "brightness": "ms-settings:display", "sound": "ms-settings:sound",
    "battery": "ms-settings:batterysaver", "power": "ms-settings:powersleep", "apps": "ms-settings:appsfeatures",
    "update": "ms-settings:windowsupdate", "notifications": "ms-settings:notifications",
    "wallpaper": "ms-settings:personalization-background", "storage": "ms-settings:storagesense",
    "mouse": "ms-settings:mousetouchpad", "keyboard": "ms-settings:typing", "privacy": "ms-settings:privacy",
    "home": "ms-settings:",
}


@tool("Open a Windows Settings page, e.g. to pair a new Bluetooth device, pick a Wi-Fi network, or change brightness.",
      {"page": {"type": "string", "enum": list(SETTINGS_PAGES)}}, ["page"])
def open_settings(page: str):
    os.startfile(SETTINGS_PAGES.get(page, "ms-settings:"))  # fixed list of Windows URIs, no user text
    return f"Opened the {page} settings."
