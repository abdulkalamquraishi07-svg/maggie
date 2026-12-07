"""Cache for repeated commands.

When a command like "open chrome" or "volume 40" has been handled once by the AI with a single, simple action,
the action and the reply are remembered. Next time the same command runs the action directly (no AI call)
and the reply plays from the voice cache, so it is almost instant.

Only actions whose result never goes stale and that need no confirmation are cached.
Weather, news, time, reminders, email, files, typing etc. always go through the AI.
"""
import json
import re
import sqlite3
import threading

from . import config

CACHEABLE_TOOLS = {
    "open_app", "web_search", "open_url", "set_volume", "set_mute", "media_control",
    "play_music", "minimize_all", "lock_screen", "take_screenshot", "focus_window", "scroll",
}
# Commands that depend on the conversation or on the current moment are never cached.
_CONTEXT_WORDS = re.compile(
    r"\b(it|that|this|these|those|again|same|him|her|them|now|today|tomorrow|yesterday|"
    r"previous|last|next one|उसे|इसे|वो|ये|फिर)\b", re.I
)
_lock = threading.Lock()


def _db():
    c = sqlite3.connect(config.DB_PATH)
    c.execute("CREATE TABLE IF NOT EXISTS command_cache(cmd TEXT PRIMARY KEY, tool TEXT, args TEXT, reply TEXT, hits INTEGER DEFAULT 0)")
    return c


def normalize(text: str) -> str:
    t = text.lower().strip()
    t = re.sub(r"\b(please|maggie|jarvis|hey|can you|could you|would you|kindly)\b", " ", t)
    t = re.sub(r"[^\w\s\u0900-\u097f]", " ", t)  # drop punctuation, keep Hindi letters
    return re.sub(r"\s+", " ", t).strip()


def cacheable_text(text: str) -> bool:
    n = normalize(text)
    return 0 < len(n) <= 80 and not _CONTEXT_WORDS.search(n)


def lookup(text: str):
    if not cacheable_text(text):
        return None
    with _lock, _db() as c:
        row = c.execute("SELECT tool, args, reply FROM command_cache WHERE cmd=?", (normalize(text),)).fetchone()
    if not row:
        return None
    return {"tool": row[0], "args": json.loads(row[1]), "reply": row[2]}


def hit(text: str):
    with _lock, _db() as c:
        c.execute("UPDATE command_cache SET hits = hits + 1 WHERE cmd=?", (normalize(text),))


def store(text: str, tool: str, args: dict, reply: str):
    if tool not in CACHEABLE_TOOLS or not reply or not cacheable_text(text) or len(reply) > 200:
        return
    with _lock, _db() as c:
        c.execute(
            "INSERT OR REPLACE INTO command_cache(cmd, tool, args, reply, hits) VALUES (?, ?, ?, ?, 0)",
            (normalize(text), tool, json.dumps(args, ensure_ascii=False), reply),
        )


def forget(text: str):
    with _lock, _db() as c:
        c.execute("DELETE FROM command_cache WHERE cmd=?", (normalize(text),))


def clear() -> int:
    with _lock, _db() as c:
        return c.execute("DELETE FROM command_cache").rowcount
