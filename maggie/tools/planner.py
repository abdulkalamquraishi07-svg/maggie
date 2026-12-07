"""Reminders and a local calendar, stored in SQLite."""
import sqlite3
import threading
import time
from datetime import datetime

from .. import config
from ..registry import S, tool

_lock = threading.Lock()


def _db():
    c = sqlite3.connect(config.DB_PATH)
    c.execute("CREATE TABLE IF NOT EXISTS reminders(id INTEGER PRIMARY KEY, text TEXT, due TEXT, done INTEGER DEFAULT 0)")
    c.execute("CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, title TEXT, start TEXT, notes TEXT)")
    return c


def _parse(ts: str) -> str:
    return datetime.fromisoformat(ts).isoformat(timespec="minutes")


@tool("Set a reminder. `when` is local time in ISO format, e.g. 2026-11-18T15:30.",
      {"text": S("What to remind about"), "when": S("ISO datetime")}, ["text", "when"])
def set_reminder(text: str, when: str):
    try:
        due = _parse(when)
    except ValueError:
        return "I couldn't understand that time."
    with _lock, _db() as c:
        c.execute("INSERT INTO reminders(text, due) VALUES (?, ?)", (text, due))
    return f"Reminder set for {due}."


@tool("List upcoming reminders.")
def list_reminders():
    with _lock, _db() as c:
        rows = c.execute("SELECT text, due FROM reminders WHERE done=0 ORDER BY due").fetchall()
    return [{"text": t, "due": d} for t, d in rows] or "No reminders."


@tool("Add a calendar event (to Google Calendar when connected, so it shows on the phone too). "
      "`start` is a local ISO datetime.",
      {"title": S("Event title"), "start": S("ISO datetime"), "notes": S("Optional notes"),
       "minutes": {"type": "integer", "description": "Length in minutes, default 60"},
       "location": S("Optional place")},
      ["title", "start"])
def add_event(title: str, start: str, notes: str = "", minutes: int = 60, location: str = ""):
    try:
        s = _parse(start)
    except ValueError:
        return "I couldn't understand that time."
    from .. import google_api

    if google_api.connected():
        try:
            google_api.calendar_add(title, start, int(minutes or 60), notes, location)
            return f"Added {title} at {s} to your Google Calendar."
        except google_api.NotConnected as e:
            return f"Error: {e}"
    with _lock, _db() as c:
        c.execute("INSERT INTO events(title, start, notes) VALUES (?, ?, ?)", (title, s, notes))
    return f"Added {title} at {s} (saved on this laptop; connect Google to sync it to your phone)."


@tool("List calendar events between two ISO dates (inclusive), from Google Calendar when connected.",
      {"from_date": S("ISO date or datetime"), "to_date": S("ISO date or datetime")},
      ["from_date", "to_date"])
def list_events(from_date: str, to_date: str):
    from .. import google_api

    end = to_date + "T23:59:59" if len(to_date) == 10 else to_date
    start = from_date + "T00:00:00" if len(from_date) == 10 else from_date
    if google_api.connected():
        try:
            return google_api.calendar_list(start, end) or "Nothing scheduled."
        except google_api.NotConnected as e:
            return f"Error: {e}"
    with _lock, _db() as c:
        rows = c.execute(
            "SELECT title, start, notes FROM events WHERE start >= ? AND start <= ? ORDER BY start",
            (from_date, to_date + "T23:59" if len(to_date) == 10 else to_date),
        ).fetchall()
    return [{"title": t, "start": s, "notes": n} for t, s, n in rows] or "Nothing scheduled."


def start_reminder_loop(speak):
    """Background thread: speaks reminders when they come due."""

    def loop():
        while True:
            now = datetime.now().isoformat(timespec="minutes")
            try:
                with _lock, _db() as c:
                    rows = c.execute("SELECT id, text FROM reminders WHERE done=0 AND due<=?", (now,)).fetchall()
                    for rid, _ in rows:
                        c.execute("UPDATE reminders SET done=1 WHERE id=?", (rid,))
                for _, text in rows:
                    from .. import notify

                    notify.send(f"🔔 Reminder: {text}")  # to the phone too, if Telegram is set up
                    speak(f"Reminder: {text}")
            except Exception as e:  # keep the loop alive
                print("reminder loop error:", e)
            time.sleep(20)

    threading.Thread(target=loop, daemon=True).start()
