"""Shut down, restart, sleep and sign out. Every one of these asks first, every time.

Before asking, Maggie checks which apps are open, so the question warns about unsaved work.
Shutdown and restart always leave a short countdown (at least 20 seconds) and can be cancelled
by saying "cancel the shutdown".
"""
import ctypes
import subprocess

from ..registry import N, tool

MIN_DELAY_S = 20
_U32, _DWM = ctypes.WinDLL("user32"), ctypes.WinDLL("dwmapi")  # private copies
_SKIP = ("program manager", "windows input experience", "microsoft text input")  # Maggie's own window is "tk"


def _is_taskbar_window(hwnd) -> bool:
    """Real app windows only: no tool windows, no owned popups, not hidden ("cloaked") system windows."""
    user32 = _U32
    user32.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    user32.GetWindow.restype = ctypes.c_void_p
    user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    _DWM.DwmGetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                                                            ctypes.c_uint]
    if user32.GetWindow(hwnd, 4):  # GW_OWNER: dialogs and popups belong to another window
        return False
    if user32.GetWindowLongW(hwnd, -20) & 0x80:  # WS_EX_TOOLWINDOW
        return False
    cloaked = ctypes.c_int(0)
    _DWM.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return not cloaked.value


def _open_apps() -> list[str]:
    try:
        from .pc import _windows

        names = []
        for hwnd, title in _windows():
            low = title.lower()
            if low == "tk" or any(s in low for s in _SKIP) or not _is_taskbar_window(hwnd):
                continue
            app = title.split(" - ")[-1].strip() or title  # "Doc1 - Word" -> "Word"
            if app not in names:
                names.append(app)
        return names
    except Exception:
        return []


def _apps_warning() -> str:
    apps = _open_apps()
    if not apps:
        return ""
    shown = ", ".join(apps[:3]) + (f" and {len(apps) - 3} more" if len(apps) > 3 else "")
    return f" You still have {shown} open, so any unsaved work could be lost."


def _when(minutes) -> str:
    m = int(minutes or 0)
    return "in about twenty seconds" if m <= 0 else f"in {m} minute{'s' if m != 1 else ''}"


def _run_shutdown(flag: str, minutes) -> str:
    seconds = max(MIN_DELAY_S, int(minutes or 0) * 60)
    r = subprocess.run(["shutdown", flag, "/t", str(seconds), "/c", "Maggie: say 'cancel the shutdown' to stop this."],
                       capture_output=True, text=True)
    if r.returncode != 0:
        if r.returncode == 1190:
            return "A shutdown is already scheduled. Say cancel the shutdown first if you want to change it."
        return f"Error: Windows refused ({(r.stderr or r.stdout).strip() or r.returncode})."
    return f"Scheduled {_when(minutes)}. Say cancel the shutdown to stop it."


@tool("Shut down the laptop, now or after some minutes. Always asks the user first and warns about open apps.",
      {"minutes": N("Minutes to wait before shutting down; 0 = now (about 20 seconds)")},
      confirm=lambda minutes=0: f"Shut down the laptop {_when(minutes)}?{_apps_warning()} Should I go ahead?")
def shutdown_pc(minutes: int = 0):
    return "Shutdown " + _run_shutdown("/s", minutes)


@tool("Restart the laptop, now or after some minutes. Always asks the user first and warns about open apps.",
      {"minutes": N("Minutes to wait before restarting; 0 = now (about 20 seconds)")},
      confirm=lambda minutes=0: f"Restart the laptop {_when(minutes)}?{_apps_warning()} Should I go ahead?")
def restart_pc(minutes: int = 0):
    return "Restart " + _run_shutdown("/r", minutes)


@tool("Cancel a scheduled shutdown or restart.")
def cancel_shutdown():
    r = subprocess.run(["shutdown", "/a"], capture_output=True, text=True)
    if r.returncode == 0:
        return "Cancelled. The laptop will stay on."
    return "There was no shutdown or restart scheduled."


@tool("Put the laptop to sleep. Asks the user first.",
      confirm=lambda: "Put the laptop to sleep now? Your apps stay open." )
def sleep_pc():
    # SetSuspendState(hibernate=False, force=False, disableWakeEvents=False)
    ok = ctypes.windll.powrprof.SetSuspendState(False, False, False)
    return "Going to sleep." if ok else "Error: Windows didn't allow sleep."


@tool("Sign out of Windows (closes all apps). Asks the user first and warns about open apps.",
      confirm=lambda: f"Sign out of Windows now?{_apps_warning()} Should I go ahead?")
def sign_out():
    subprocess.Popen(["shutdown", "/l"])
    return "Signing out."
