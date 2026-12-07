"""Send short notifications to the user's other devices (for now: Telegram, if set up).
Reminders, alarms and timers call notify.send() as well as speaking."""
import threading

_sinks = []
_photo_sinks = []  # fn(data: bytes, caption: str, filename: str): sends a picture to the phone
_lock = threading.Lock()


def add_sink(fn):
    with _lock:
        _sinks.append(fn)


def add_photo_sink(fn):
    with _lock:
        _photo_sinks.append(fn)


def can_send_photos() -> bool:
    with _lock:
        return bool(_photo_sinks)


def send_photo(data: bytes, caption: str = "", filename: str = "screenshot.png") -> int:
    """Send a picture to the user's phone. Returns how many channels took it; raises if every one failed."""
    with _lock:
        sinks = list(_photo_sinks)
    sent, last = 0, None
    for fn in sinks:
        try:
            fn(data, caption, filename)
            sent += 1
        except Exception as e:
            last = e
            print("sending the picture failed:", e, flush=True)
    if sinks and not sent:
        raise last
    return sent


def available() -> bool:
    """Is any phone channel (Telegram) connected?"""
    with _lock:
        return bool(_sinks)


def send(text: str):
    with _lock:
        sinks = list(_sinks)
    for fn in sinks:
        try:
            fn(text)
        except Exception as e:
            print("notification failed:", e, flush=True)
