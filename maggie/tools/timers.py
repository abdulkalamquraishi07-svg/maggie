"""Timers ("10 minutes") and alarms ("7 am every weekday"). Kept in maggie.db, so they survive a restart.
When one goes off Maggie plays a tone, says what it was for, and sends it to your phone if Telegram is set up."""
import sqlite3
import threading
import time
from datetime import datetime, timedelta

import numpy as np

from .. import config, notify
from ..registry import N, S, tool

_lock = threading.Lock()
REPEATS = ("once", "daily", "weekdays", "weekends")


def _db():
    c = sqlite3.connect(config.DB_PATH)
    c.execute("CREATE TABLE IF NOT EXISTS alarms(id INTEGER PRIMARY KEY, kind TEXT, label TEXT, due TEXT, "
              "repeat TEXT DEFAULT 'once', active INTEGER DEFAULT 1)")
    return c


def _say_duration(sec: int) -> str:
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    parts = [f"{h} hour{'s' if h != 1 else ''}"] * bool(h) + [f"{m} minute{'s' if m != 1 else ''}"] * bool(m) + \
            [f"{s} second{'s' if s != 1 else ''}"] * bool(s and not h)
    return " ".join(parts) or "0 seconds"


def _next(when: datetime, repeat: str, after: datetime) -> datetime:
    while when <= after or (repeat == "weekdays" and when.weekday() >= 5) or \
            (repeat == "weekends" and when.weekday() < 5):
        when += timedelta(days=1)
    return when


@tool("Start a countdown timer, e.g. 10 minutes for tea or a 25 minute focus session.",
      {"minutes": N("Minutes (can be 0)"), "seconds": N("Extra seconds (optional)"),
       "label": S("What it's for, e.g. 'tea'. Optional.")})
def set_timer(minutes: int = 0, seconds: int = 0, label: str = ""):
    total = max(0, int(minutes or 0)) * 60 + max(0, int(seconds or 0))
    if total < 5:
        return "Tell me how long the timer should be."
    if total > 24 * 3600:
        return "Timers can be up to 24 hours. For later than that, set an alarm or a reminder."
    due = datetime.now() + timedelta(seconds=total)
    with _lock, _db() as c:
        c.execute("INSERT INTO alarms(kind, label, due) VALUES ('timer', ?, ?)", (label or "", due.isoformat()))
    return f"Timer set for {_say_duration(total)}" + (f" for {label}." if label else ".")


@tool("Set an alarm at a clock time, once or repeating (daily, weekdays, weekends).",
      {"time": S("24-hour time HH:MM like 07:00 or 18:30, or an ISO datetime for a specific day"),
       "label": S("What it's for (optional)"), "repeat": {"type": "string", "enum": list(REPEATS)}}, ["time"])
def set_alarm(time: str, label: str = "", repeat: str = "once"):
    repeat = repeat if repeat in REPEATS else "once"
    now = datetime.now()
    try:
        if "T" in time or "-" in time:
            when = datetime.fromisoformat(time)
        else:
            h, m = [int(x) for x in time.strip().split(":")[:2]]
            when = now.replace(hour=h, minute=m, second=0, microsecond=0)
    except ValueError:
        return "I couldn't understand that time."
    when = _next(when, repeat, now)  # the next matching moment after now (7:00 already passed -> tomorrow)
    with _lock, _db() as c:
        c.execute("INSERT INTO alarms(kind, label, due, repeat) VALUES ('alarm', ?, ?, ?)",
                  (label or "", when.isoformat(), repeat))
    day = "today" if when.date() == now.date() else "tomorrow" if when.date() == (now + timedelta(days=1)).date() \
        else when.strftime("%A %d %B")
    return f"Alarm set for {when.strftime('%H:%M')} {day}" + (f", {repeat}" if repeat != "once" else "") + \
        (f", for {label}." if label else ".")


@tool("List active timers and alarms with how long is left.")
def list_timers():
    now = datetime.now()
    with _lock, _db() as c:
        rows = c.execute("SELECT id, kind, label, due, repeat FROM alarms WHERE active=1 ORDER BY due").fetchall()
    out = []
    for i, kind, label, due, repeat in rows:
        d = datetime.fromisoformat(due)
        out.append({"id": i, "kind": kind, "label": label, "at": d.strftime("%a %H:%M:%S"),
                    "left": _say_duration(max(0, (d - now).total_seconds())), "repeat": repeat})
    return out or "No timers or alarms."


@tool("Cancel timers or alarms by label, by id, or 'all'.",
      {"which": S("A label like 'tea', an id from list_timers, 'timers', 'alarms' or 'all'")}, ["which"])
def cancel_timer(which: str):
    w = (which or "").strip().lower()
    with _lock, _db() as c:
        if w in ("all", "everything"):
            n = c.execute("UPDATE alarms SET active=0 WHERE active=1").rowcount
        elif w in ("timers", "timer", "alarms", "alarm"):
            n = c.execute("UPDATE alarms SET active=0 WHERE active=1 AND kind=?", (w.rstrip("s"),)).rowcount
        elif w.isdigit():
            n = c.execute("UPDATE alarms SET active=0 WHERE active=1 AND id=?", (int(w),)).rowcount
        else:
            n = c.execute("UPDATE alarms SET active=0 WHERE active=1 AND lower(label) LIKE ?", (f"%{w}%",)).rowcount
    return f"Cancelled {n}." if n else "Nothing matched."


# ---------------------------------------------------------------- ringing

def _tone() -> np.ndarray:
    rate = 24000
    beep = lambda f, d: np.sin(2 * np.pi * f * np.arange(int(rate * d)) / rate)
    gap = np.zeros(int(rate * 0.08))
    one = np.concatenate([beep(988, 0.12), gap, beep(988, 0.12), gap, beep(1319, 0.22), np.zeros(int(rate * 0.4))])
    env = np.minimum(1, np.minimum(np.arange(len(one)), np.arange(len(one))[::-1]) / (rate * 0.005))
    return (np.tile(one * env, 3) * 0.35).astype(np.float32)


def start_loop(speak):
    """Check every second; ring anything that's due."""
    tone = _tone()

    def ring(kind, label):
        import sounddevice as sd

        text = (f"Your {label} timer is done." if label else "Your timer is done.") if kind == "timer" else \
            (f"It's time: {label}." if label else "This is your alarm.")
        print(f"({kind} going off: {label!r})", flush=True)
        notify.send(("⏰ " if kind == "alarm" else "⏲️ ") + text)
        for _ in range(2 if kind == "alarm" else 1):
            try:
                sd.play(tone, 24000)
                sd.wait()
            except Exception as e:
                print("alarm sound failed:", e, flush=True)
            speak(text)

    def loop():
        while True:
            now = datetime.now()
            try:
                due = []
                with _lock, _db() as c:
                    rows = c.execute("SELECT id, kind, label, due, repeat FROM alarms WHERE active=1 AND due<=?",
                                     (now.isoformat(),)).fetchall()
                    for i, kind, label, when, repeat in rows:
                        if repeat == "once" or kind == "timer":
                            c.execute("UPDATE alarms SET active=0 WHERE id=?", (i,))
                        else:
                            nxt = _next(datetime.fromisoformat(when), repeat, now)
                            c.execute("UPDATE alarms SET due=? WHERE id=?", (nxt.isoformat(), i))
                        if (now - datetime.fromisoformat(when)).total_seconds() < 15 * 60:  # skip long-missed ones
                            due.append((kind, label))
                for kind, label in due:
                    threading.Thread(target=ring, args=(kind, label), daemon=True).start()
            except Exception as e:
                print("timer loop error:", e, flush=True)
            time.sleep(1)

    threading.Thread(target=loop, daemon=True, name="timers").start()
